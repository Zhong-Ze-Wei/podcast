# -*- coding: utf-8 -*-
"""批量转录任务台账：把批次写进 Mongo，后端重启后自动补跑未完成单集。

说明：TaskQueue 本身是内存线程池，闭包无法跨进程持久化；这里持久化的是
「哪些单集要转写、用什么引擎」这一层业务意图。启动恢复线程重新提交任务，
已完成的单集通过 has_transcript 判断跳过。
"""
import logging
from datetime import datetime

from bson import ObjectId

from ..models.episode import Episode
from .episode_processing_service import EpisodeProcessingService, ProcessingConflict, ProcessingSubmissionFailed
from .task_queue import task_queue
from .transcription_service import TranscriptionService

logger = logging.getLogger(__name__)


def record_jobs(db, episode_ids, provider):
    """记录一批待转写单集（幂等，不覆盖已完成记录）。"""
    now = datetime.utcnow()
    count = 0
    for raw in episode_ids:
        try:
            episode_id = str(ObjectId(str(raw)))
        except Exception:
            continue
        db.transcription_jobs.update_one(
            {"episode_id": episode_id},
            {"$set": {"provider": provider, "status": "queued", "updated_at": now},
             "$setOnInsert": {"created_at": now, "attempts": 0}},
            upsert=True,
        )
        count += 1
    return count


def mark_status(db, episode_id, status, error=None):
    updates = {"status": status, "updated_at": datetime.utcnow()}
    if error:
        updates["last_error"] = str(error)[:500]
    db.transcription_jobs.update_one({"episode_id": str(episode_id)}, {"$set": updates})


def mark_completed(db, episode_id):
    db.transcription_jobs.update_one(
        {"episode_id": str(episode_id)},
        {"$set": {"status": "completed", "updated_at": datetime.utcnow()}},
    )


def resume_pending(db):
    """重新提交未完成任务；返回 (resubmitted, skipped, failed)。"""
    processing = EpisodeProcessingService(db, task_queue)
    resubmitted = skipped = failed = 0
    for job in list(db.transcription_jobs.find({"status": {"$in": ["queued", "submitted", "running"]}})):
        episode_id = job.get("episode_id")
        try:
            oid = ObjectId(episode_id)
        except Exception:
            mark_status(db, episode_id, "failed", "invalid episode id")
            failed += 1
            continue
        episode = db.episodes.find_one({"_id": oid})
        if not episode:
            mark_status(db, episode_id, "failed", "episode missing")
            failed += 1
            continue
        if episode.get("has_transcript") or db.transcripts.find_one({"episode_id": oid}):
            mark_completed(db, episode_id)
            skipped += 1
            continue
        if episode.get("status") in Episode.PROCESSING_STATUSES:
            active = db.tasks.find_one({"episode_id": str(oid), "status": {"$in": ["pending", "processing"]}})
            if active:
                skipped += 1
                continue
            db.episodes.update_one({"_id": oid}, {"$set": {"status": "new"}})
            episode = db.episodes.find_one({"_id": oid}) or episode
        provider = job.get("provider") or "local_paraformer"
        from . import remote_asr
        if remote_asr.enabled():
            remote_asr.enqueue(db, episode, provider)
            mark_status(db, episode_id, 'submitted')
            resubmitted += 1
            continue
        dedup_key = f"transcribe:{oid}:{provider}:auto"

        def do_transcribe(progress_callback=None, _oid=str(oid)):
            return TranscriptionService(db).run(
                _oid, provider=provider, language=None,
                download_if_needed=True, progress_callback=progress_callback,
            )

        def rollback(error, _oid=str(oid)):
            TranscriptionService(db).restore_episode_status(_oid, error)

        try:
            processing.submit(episode, "transcribe", dedup_key, do_transcribe, None, on_failure=rollback)
        except (ProcessingConflict, ProcessingSubmissionFailed) as error:
            mark_status(db, episode_id, "failed", error)
            failed += 1
        else:
            db.transcription_jobs.update_one(
                {"episode_id": episode_id},
                {"$set": {"status": "submitted", "updated_at": datetime.utcnow()},
                 "$inc": {"attempts": 1}},
            )
            resubmitted += 1
    if resubmitted or failed:
        logger.info("批量转录恢复：resubmitted=%d skipped=%d failed=%d", resubmitted, skipped, failed)
    return resubmitted, skipped, failed


def start_resumer(app):
    """启动后延迟 20 秒补跑上次中断的批量转录。"""
    import threading
    import time

    def run():
        time.sleep(20)
        try:
            with app.app_context():
                resume_pending(app.db)
        except Exception:
            logger.exception("批量转录恢复失败")

    threading.Thread(target=run, name="transcription-job-resumer", daemon=True).start()
