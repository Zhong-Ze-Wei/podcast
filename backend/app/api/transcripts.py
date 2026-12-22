# -*- coding: utf-8 -*-
"""
Transcripts API

转录管理接口
"""
import os

from flask import Blueprint, current_app, request
from bson import ObjectId
from bson.errors import InvalidId
from datetime import datetime

from ..models.episode import Episode
from ..models.transcript import Transcript, to_bson_safe
from ..services.task_queue import task_queue
from ..services import remote_asr
from ..services.episode_processing_service import EpisodeProcessingService, ProcessingConflict, ProcessingSubmissionFailed
from ..services.transcription_service import (
    TranscriptionService,
    _transcribe_video_sync as _run_video_transcription,
    _transcribe_with_assemblyai as _run_assemblyai,
    TRANSCRIPTION_PROVIDER_AUTO,
    TRANSCRIPTION_PROVIDER_OFFICIAL,
    TRANSCRIPTION_PROVIDER_LOCAL_WHISPER,
    TRANSCRIPTION_PROVIDER_LOCAL_WHISPERX,
    TRANSCRIPTION_PROVIDER_LOCAL_PARAFORMER,
    TRANSCRIPTION_PROVIDER_LOCAL_QWEN,
    TRANSCRIPTION_PROVIDER_LOCAL_AUTO,
    LOCAL_ASR_PROVIDERS,
    TRANSCRIPTION_PROVIDER_ASSEMBLYAI,
    TRANSCRIPTION_PROVIDER_MANUAL,
    SUPPORTED_TRANSCRIPTION_PROVIDERS,
    SUPPORTED_TRANSCRIPTION_LANGUAGES,
    CLOUD_TRANSCRIPTION_DISABLED_MESSAGE,
    _get_requested_provider,
    _get_requested_language,
    _resolve_transcription_provider,
    LOCAL_AI_INSTALL_HINT,
    _local_ai_available,
    _is_cloud_transcription_enabled,
    _get_local_audio_path,
    _download_official_transcript,
    _build_plain_text_segments,
    _should_ai_normalize_transcript,
    _save_transcript,
)

from ..services.youtube_service import YouTubeService
from ..services.bilibili_service import BilibiliService
from ..services.transcript_fetcher import TranscriptFetcher
from ..services.transcript_postprocessor import normalize_transcript
from .utils import success_response, error_response
from .decorators import require_role, current_owner_id, owner_filter, require_auth

transcripts_bp = Blueprint("transcripts", __name__)






def get_db():
    from .. import get_db as _get_db
    return _get_db()
















@transcripts_bp.route("/<episode_id>", methods=["GET"])
@require_auth
def get_transcript(episode_id):
    """获取单集转录"""
    db = get_db()

    try:
        oid = ObjectId(episode_id)
    except InvalidId:
        return error_response("Invalid episode ID", "INVALID_ID", 400)

    episode = db.episodes.find_one(owner_filter({"_id": oid}))
    if not episode:
        return error_response("Episode not found", "EPISODE_NOT_FOUND", 404)

    transcript = db.transcripts.find_one(owner_filter({"episode_id": oid}))
    if not transcript:
        return error_response("Transcript not found", "TRANSCRIPT_NOT_FOUND", 404)

    return success_response(Transcript.to_response(transcript))


def _episode_is_downloadable(episode):
    """是否有可取音频：直链 audio_url，或能按 guid 下载的 YouTube/B站。"""
    if (episode.get("audio_url") or "").strip():
        return True
    guid = episode.get("guid") or ""
    return guid.startswith("youtube:") or guid.startswith("bilibili:")


def _parse_episode_ids(raw_ids):
    """把外部传入的 episode_id 列表解析成去重后的 ObjectId。返回 (oids, invalid)。"""
    oids, invalid, seen = [], 0, set()
    for raw in raw_ids:
        try:
            oid = ObjectId(str(raw))
        except (InvalidId, TypeError):
            invalid += 1
            continue
        if oid not in seen:
            seen.add(oid)
            oids.append(oid)
    return oids, invalid


@transcripts_bp.route("/batch", methods=["POST"])
@require_role("user", "admin")
def batch_transcribe():
    """批量提交转录任务。

    默认挑"无转录且可下载"的单集，按发布时间从新到旧；传入 episode_ids 时
    只处理这些指定单集（周报「先补齐本期文稿」用）。每期依次判断：已有文稿→
    跳过、没有可取音频→跳过、正在处理→跳过，其余提交本地 ASR。
    """
    db = get_db()
    payload = request.get_json(silent=True) or {}

    provider = str(payload.get("provider") or "local_auto").strip().lower()
    if provider not in {"local_auto", "local_paraformer", "local_qwen", "local_spk"}:
        return error_response("批量转录仅支持本地 ASR 服务（local_auto/local_paraformer/local_qwen/local_spk）", "UNSUPPORTED_TRANSCRIPTION_PROVIDER", 400)

    try:
        limit = int(payload.get("limit", 20))
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(limit, 100))

    processing = EpisodeProcessingService(db, task_queue)
    submitted, skipped_busy, skipped_done, skipped_unavailable, skipped_missing = 0, 0, 0, 0, 0
    task_ids, submitted_ids = [], []

    requested = payload.get("episode_ids")
    if isinstance(requested, list) and requested:
        oids, invalid = _parse_episode_ids(requested)
        skipped_missing += invalid
        docs = {doc["_id"]: doc for doc in db.episodes.find({"_id": {"$in": oids}})}
        episodes = [docs[oid] for oid in oids if oid in docs]
        skipped_missing += len(oids) - len(episodes)
    else:
        feed_id = payload.get("feed_id")
        feed_filter = {}
        if feed_id:
            try:
                feed_filter["feed_id"] = ObjectId(feed_id)
            except Exception:
                return error_response("Invalid feed_id", "INVALID_FEED_ID", 400)
        episodes = list(db.episodes.find(
            {"$and": [
                {"has_transcript": {"$ne": True}},
                {"$or": [
                    {"audio_url": {"$nin": [None, ""]}},
                    {"guid": {"$regex": "^(youtube:|bilibili:)"}},
                ]},
                {"status": {"$nin": list(Episode.PROCESSING_STATUSES)}},
                feed_filter,
            ]},
            sort=[("published", -1)],
        ).limit(limit * 3))

    for episode in episodes:
        if submitted >= limit:
            break
        oid = episode["_id"]
        if episode.get("has_transcript") or db.transcripts.find_one({"episode_id": oid}):
            skipped_done += 1
            continue
        if not _episode_is_downloadable(episode):
            skipped_unavailable += 1
            continue
        if remote_asr.enabled():
            task_ids.append(remote_asr.enqueue(db, episode, provider, owner_id=current_owner_id()))
            submitted_ids.append(str(oid))
            submitted += 1
            continue
        if episode.get("status") in Episode.PROCESSING_STATUSES:
            skipped_busy += 1
            continue
        dedup_key = f"transcribe:{oid}:{provider}:auto"
        try:
            if processing.active_task_id(oid, "transcribe", dedup_key):
                skipped_busy += 1
                continue
        except ProcessingConflict:
            skipped_busy += 1
            continue

        def do_transcribe(progress_callback=None, _oid=str(oid)):
            return TranscriptionService(db).run(
                _oid, provider=provider, language=None,
                download_if_needed=True, progress_callback=progress_callback,
            )

        def rollback(error, _oid=str(oid)):
            TranscriptionService(db).restore_episode_status(_oid, error)

        try:
            task_id = processing.submit(
                episode, "transcribe", dedup_key, do_transcribe, current_owner_id(),
                on_failure=rollback,
            )
        except (ProcessingConflict, ProcessingSubmissionFailed):
            skipped_busy += 1
            continue
        submitted += 1
        task_ids.append(task_id)
        submitted_ids.append(str(oid))

    if submitted_ids and not remote_asr.enabled():
        from ..services.transcription_job_service import record_jobs

        record_jobs(db, submitted_ids, provider)

    remaining = db.episodes.count_documents({
        "has_transcript": {"$ne": True},
        "status": {"$nin": list(Episode.PROCESSING_STATUSES)},
    })
    return success_response({
        "submitted": submitted,
        "skipped_busy": skipped_busy,
        "skipped_done": skipped_done,
        "skipped_unavailable": skipped_unavailable,
        "skipped_missing": skipped_missing,
        "task_ids": task_ids,
        "episode_ids": submitted_ids,
        "remaining": remaining,
    })


@transcripts_bp.route("/batch/status", methods=["GET"])
@require_auth
def batch_transcribe_status():
    """轮询一批单集的文稿状态：供「先补齐本期文稿」显示进度与实时计数。"""
    db = get_db()
    raw = request.args.get("episode_ids", "")
    ids = [part.strip() for part in raw.split(",") if part.strip()]
    empty = {"episodes": [], "totals": {"total": 0, "with_transcript": 0, "processing": 0, "failed": 0}}
    if not ids:
        return success_response(empty)
    if len(ids) > 200:
        return error_response("一次最多查询 200 期", "TOO_MANY_EPISODE_IDS", 400)
    oids, _invalid = _parse_episode_ids(ids)
    episodes = {doc["_id"]: doc for doc in db.episodes.find({"_id": {"$in": oids}})}
    transcript_ids = {doc["episode_id"] for doc in db.transcripts.find({"episode_id": {"$in": oids}}, {"episode_id": 1})}
    latest_task = {}
    for task in db.tasks.find({"episode_id": {"$in": [str(oid) for oid in oids]}, "task_type": "transcribe"}):
        key = str(task.get("episode_id"))
        previous = latest_task.get(key)
        if previous is None or (task.get("created_at") or datetime.min) >= (previous.get("created_at") or datetime.min):
            latest_task[key] = task

    rows = []
    totals = {"total": 0, "with_transcript": 0, "processing": 0, "failed": 0}
    for oid in oids:
        episode = episodes.get(oid)
        if episode is None:
            continue
        has_transcript = bool(episode.get("has_transcript")) or oid in transcript_ids
        task = latest_task.get(str(oid)) or {}
        task_status = task.get("status")
        if has_transcript:
            totals["with_transcript"] += 1
        elif task_status in {"pending", "processing"} or episode.get("status") in Episode.PROCESSING_STATUSES:
            totals["processing"] += 1
        else:
            totals["failed"] += 1
        totals["total"] += 1
        rows.append({
            "episode_id": str(oid),
            "has_transcript": has_transcript,
            "status": episode.get("status"),
            "task_status": task_status,
            "progress": 100 if has_transcript else int(task.get("progress") or 0),
            "progress_message": task.get("progress_message"),
            "error": task.get("error_message"),
        })
    return success_response({"episodes": rows, "totals": totals})


@transcripts_bp.route("/<episode_id>", methods=["POST"])
@require_role("user", "admin")
def create_transcript(episode_id):
    """创建转录任务 (异步) - 使用AssemblyAI直接转录音频URL"""
    db = get_db()

    try:
        oid = ObjectId(episode_id)
    except InvalidId:
        return error_response("Invalid episode ID", "INVALID_ID", 400)

    episode = db.episodes.find_one(owner_filter({"_id": oid}))
    if not episode:
        return error_response("Episode not found", "EPISODE_NOT_FOUND", 404)

    payload = request.get_json(silent=True) or {}
    requested_provider = _get_requested_provider(payload)
    if not requested_provider:
        return error_response(
            "Unsupported transcription provider",
            "UNSUPPORTED_TRANSCRIPTION_PROVIDER",
            400
        )

    requested_language = _get_requested_language(payload)
    if requested_language is None and str(payload.get("language", "auto")).strip().lower() not in {"", "auto"}:
        return error_response(
            "Unsupported transcription language",
            "UNSUPPORTED_TRANSCRIPTION_LANGUAGE",
            400
        )

    download_if_needed = payload.get("download_if_needed", False)
    if not isinstance(download_if_needed, bool):
        return error_response("download_if_needed must be boolean", "INVALID_DOWNLOAD_IF_NEEDED", 400)

    provider = _resolve_transcription_provider(requested_provider, episode)
    if not provider:
        return error_response(
            "No official transcript is available. Choose local_whisper or assemblyai explicitly.",
            "TRANSCRIPTION_PROVIDER_REQUIRED",
            400
        )
    if provider == TRANSCRIPTION_PROVIDER_MANUAL:
        return error_response(
            "Manual transcripts are not available from this endpoint yet.",
            "MANUAL_TRANSCRIPT_REQUIRED",
            400
        )
    if provider == TRANSCRIPTION_PROVIDER_OFFICIAL and not episode.get("transcript_url"):
        return error_response(
            "No official transcript URL available for this episode",
            "NO_TRANSCRIPT_URL",
            400
        )
    if provider in {TRANSCRIPTION_PROVIDER_LOCAL_WHISPER, TRANSCRIPTION_PROVIDER_LOCAL_WHISPERX}:
        if not _local_ai_available(provider):
            return error_response(LOCAL_AI_INSTALL_HINT, "LOCAL_AI_NOT_INSTALLED", 400)
        if not _get_local_audio_path(episode) and not download_if_needed:
            return error_response(
                "Local audio file not found for this episode",
                "LOCAL_AUDIO_NOT_FOUND",
                400
            )
    if provider in LOCAL_ASR_PROVIDERS | {TRANSCRIPTION_PROVIDER_LOCAL_AUTO}:
        if remote_asr.enabled():
            try:
                task_id = remote_asr.enqueue(db, episode, provider, requested_language, current_owner_id())
            except ValueError as error:
                return error_response(str(error), 'ASR_JOB_CONFLICT', 409)
            return success_response({'task_id': task_id, 'status': 'queued', 'provider': provider})
        from ..services.transcription_service import ASR_SERVICE_UNREACHABLE_HINT, local_asr_available

        engines = {"paraformer", "qwen"} if provider == TRANSCRIPTION_PROVIDER_LOCAL_AUTO else (
            {"paraformer"} if provider == TRANSCRIPTION_PROVIDER_LOCAL_PARAFORMER
            else {"qwen"} if provider == TRANSCRIPTION_PROVIDER_LOCAL_QWEN
            else {"spk"}
        )
        if not local_asr_available(engines):
            return error_response(ASR_SERVICE_UNREACHABLE_HINT, "ASR_SERVICE_UNREACHABLE", 400)
    if provider in {TRANSCRIPTION_PROVIDER_LOCAL_WHISPER, TRANSCRIPTION_PROVIDER_LOCAL_WHISPERX} and download_if_needed:
        if not _get_local_audio_path(episode) and not episode.get("audio_url") and not episode.get("guid", "").startswith(("youtube:", "bilibili:")):
            return error_response("No downloadable audio available", "NO_AUDIO_URL", 400)
    if provider == TRANSCRIPTION_PROVIDER_ASSEMBLYAI:
        if not _is_cloud_transcription_enabled():
            return error_response(
                CLOUD_TRANSCRIPTION_DISABLED_MESSAGE,
                "CLOUD_TRANSCRIPTION_DISABLED",
                423
            )
        if not episode.get("audio_url"):
            return error_response(
                "No audio URL available for this episode",
                "NO_AUDIO_URL",
                400
            )

    episode_status = episode.get("status", "new")
    dedup_key = f"transcribe:{oid}:{provider}:{requested_language or 'auto'}"
    processing = EpisodeProcessingService(db, task_queue)
    try:
        existing = processing.active_task_id(oid, "transcribe", dedup_key)
    except ProcessingConflict as error:
        return error_response(str(error), "TASK_IN_PROGRESS", 409)
    if existing:
        return success_response({"task_id": existing, "status": "queued", "provider": provider, "language": requested_language or "auto"})
    if episode.get("has_transcript") or episode_status in [Episode.STATUS_TRANSCRIBED, Episode.STATUS_SUMMARIZING, Episode.STATUS_SUMMARIZED]:
        return error_response("Episode already has a transcript", "ALREADY_TRANSCRIBED", 400)

    # 提交转录任务
    def do_transcribe(progress_callback=None):
        return TranscriptionService(db).run(
            str(oid),
            provider=provider,
            language=requested_language,
            download_if_needed=download_if_needed,
            progress_callback=progress_callback,
        )

    def rollback_episode_status(error):
        TranscriptionService(db).restore_episode_status(str(oid), error)


    try:
        task_id = processing.submit(
            episode, "transcribe", dedup_key, do_transcribe, current_owner_id(),
            on_failure=rollback_episode_status,
        )
    except ProcessingConflict as error:
        return error_response(str(error), "TASK_IN_PROGRESS", 409)
    except ProcessingSubmissionFailed as error:
        return error_response(str(error), "TASK_SUBMIT_FAILED", 503)

    return success_response({
        "task_id": task_id,
        "status": "queued",
        "provider": provider,
        "language": requested_language or "auto"
    })


@transcripts_bp.route("/<episode_id>/fetch-video-audio", methods=["POST"])
@require_role("user", "admin")
def transcribe_video_episode(episode_id):
    """
    视频剧集"立即转写"：yt-dlp 下载音轨 → 本地 Whisper 转写。

    适用于无字幕/字幕被禁用/字幕被串台校验拒收的 YouTube / B站剧集。
    """
    db = get_db()

    try:
        oid = ObjectId(episode_id)
    except InvalidId:
        return error_response("Invalid episode ID", "INVALID_ID", 400)

    episode = db.episodes.find_one(owner_filter({"_id": oid}))
    if not episode:
        return error_response("Episode not found", "EPISODE_NOT_FOUND", 404)

    from ..services.transcription_service import ASR_SERVICE_UNREACHABLE_HINT, local_asr_available

    if remote_asr.enabled():
        try:
            task_id = remote_asr.enqueue(db, episode, owner_id=current_owner_id())
        except ValueError as error:
            return error_response(str(error), 'ASR_JOB_CONFLICT', 409)
        return success_response({'task_id': task_id, 'status': 'queued'})

    # 视频剧集"立即转写"现在走语言路由的本地 ASR（中文 paraformer / 英文 qwen），
    # 不再依赖装进 venv 的 WhisperX（那是遗留引擎）
    if not local_asr_available({"paraformer", "qwen"}):
        return error_response(ASR_SERVICE_UNREACHABLE_HINT, "ASR_SERVICE_UNREACHABLE", 400)

    guid = episode.get("guid", "")
    if guid.startswith("youtube:"):
        service, vid = YouTubeService, guid.replace("youtube:", "")
    elif guid.startswith("bilibili:"):
        service, vid = BilibiliService, guid.replace("bilibili:", "")
    else:
        return error_response(
            "Episode is not a video episode", "NOT_VIDEO_EPISODE", 400
        )

    processing = EpisodeProcessingService(db, task_queue)
    dedup_key = f"transcribe:{oid}:local_whisperx:auto"
    try:
        existing = processing.active_task_id(oid, "transcribe", dedup_key)
    except ProcessingConflict as error:
        return error_response(str(error), "TASK_IN_PROGRESS", 409)
    if existing:
        return success_response({"task_id": existing, "status": "queued"})
    if db.transcripts.find_one({"episode_id": oid}):
        return error_response("Episode already has a transcript", "ALREADY_TRANSCRIBED", 400)

    def do_fetch_and_transcribe(progress_callback=None):
        return _transcribe_video_sync(str(oid), service, vid, progress_callback)

    try:
        task_id = processing.submit(
            episode, "transcribe", dedup_key, do_fetch_and_transcribe, current_owner_id(),
            on_failure=lambda error: TranscriptionService(db).restore_episode_status(str(oid), error),
        )
    except ProcessingConflict as error:
        return error_response(str(error), "TASK_IN_PROGRESS", 409)
    except ProcessingSubmissionFailed as error:
        return error_response(str(error), "TASK_SUBMIT_FAILED", 503)
    return success_response({"task_id": task_id, "status": "queued"})


def _transcribe_video_sync(episode_id, service, vid, progress_callback=None):
    return _run_video_transcription(get_db(), episode_id, service, vid, progress_callback)










def _transcribe_sync(episode_id, provider=TRANSCRIPTION_PROVIDER_AUTO, language=None, progress_callback=None):
    return TranscriptionService(get_db()).run(episode_id, provider, language, progress_callback=progress_callback)


def _transcribe_with_assemblyai(audio_url, episode_oid, episode, progress_callback=None, language=None):
    return _run_assemblyai(get_db(), audio_url, episode_oid, episode, progress_callback, language)


@transcripts_bp.route("/<episode_id>", methods=["DELETE"])
@require_role("user", "admin")
def delete_transcript(episode_id):
    """删除转录"""
    db = get_db()

    try:
        oid = ObjectId(episode_id)
    except InvalidId:
        return error_response("Invalid episode ID", "INVALID_ID", 400)

    episode = db.episodes.find_one(owner_filter({"_id": oid}))
    if not episode:
        return error_response("Episode not found", "EPISODE_NOT_FOUND", 404)

    processing = EpisodeProcessingService(db, task_queue)
    try:
        with processing.edit_artifacts(oid):
            result = db.transcripts.delete_one(owner_filter({"episode_id": oid}))
            if result.deleted_count == 0:
                return error_response("Transcript not found", "TRANSCRIPT_NOT_FOUND", 404)
            db.episodes.update_one({"_id": oid}, {"$set": {"has_transcript": False}})
            processing.restore_status(oid, "transcribe", None)
    except ProcessingConflict as error:
        return error_response(str(error), "TASK_IN_PROGRESS", 409)

    return success_response(message="Transcript deleted successfully")


@transcripts_bp.route("/<episode_id>/fetch", methods=["POST"])
@require_role("user", "admin")
def fetch_external_transcript(episode_id):
    """从外部URL获取转录"""
    db = get_db()

    try:
        oid = ObjectId(episode_id)
    except InvalidId:
        return error_response("Invalid episode ID", "INVALID_ID", 400)

    episode = db.episodes.find_one(owner_filter({"_id": oid}))
    if not episode:
        return error_response("Episode not found", "EPISODE_NOT_FOUND", 404)

    # 获取转录URL
    transcript_url = episode.get("transcript_url")
    if not transcript_url:
        return error_response("No transcript URL available for this episode", "NO_TRANSCRIPT_URL", 400)

    # 抓取转录
    result, error = TranscriptFetcher.fetch_transcript_result(transcript_url)
    if error:
        return error_response(error, "FETCH_FAILED", 400)
    text = result.text if result else ""
    segments = result.segments or _build_plain_text_segments(text)

    # Network fetching finishes before the short shared resource-write lock.
    processing = EpisodeProcessingService(db, task_queue)
    try:
        with processing.edit_artifacts(oid) as current:
            _save_transcript(db, oid, current, text, segments, source="external", model="fetched")
            processing.restore_status(oid, "transcribe", None)
    except ProcessingConflict as error:
        return error_response(str(error), "TASK_IN_PROGRESS", 409)

    return success_response({
        "text_length": len(text),
        "source": "external",
        "transcript_url": transcript_url
    }, "Transcript fetched successfully")


@transcripts_bp.route("/<episode_id>/check-external", methods=["GET"])
@require_auth
def check_external_transcript(episode_id):
    """检查是否有可用的外部转录"""
    db = get_db()

    try:
        oid = ObjectId(episode_id)
    except InvalidId:
        return error_response("Invalid episode ID", "INVALID_ID", 400)

    episode = db.episodes.find_one(owner_filter({"_id": oid}))
    if not episode:
        return error_response("Episode not found", "EPISODE_NOT_FOUND", 404)

    transcript_url = episode.get("transcript_url")
    if not transcript_url:
        return success_response({
            "has_external_transcript": False,
            "transcript_url": None
        })

    # 验证URL是否可访问
    is_valid = TranscriptFetcher.validate_transcript_url(transcript_url)

    return success_response({
        "has_external_transcript": is_valid,
        "transcript_url": transcript_url if is_valid else None
    })
