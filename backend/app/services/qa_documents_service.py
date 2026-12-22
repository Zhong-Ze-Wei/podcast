# -*- coding: utf-8 -*-
"""文档问答的文档层：简报报告入检索索引 + 单集上下文（人物卡 / 要点摘要）。

「文档」= 一切可被问答引用的内容：单集转录文稿（transcript_chunks 的
episode 轨道）与简报报告（本模块维护的 briefing 轨道）。两条轨道共用
transcript_chunks 集合，靠 doc_type 区分，检索层无需感知差别。
"""
import hashlib
import json
import logging
import os
import re
from datetime import datetime

logger = logging.getLogger(__name__)

BRIEFING_RUNTIME_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), ".runtime", "briefing-reports")

MAX_PEOPLE_PROMPT_CHARS = 3000
MAX_DIGEST_PROMPT_CHARS = 6000


def _runtime_path(db, report):
    """报告 JSON 的宿主路径；容器内挂载在 /app/.runtime。"""
    raw = (report.get("path") or "").strip()
    candidates = [
        raw if os.path.isabs(raw) else (os.path.join(BRIEFING_RUNTIME_DIR, raw) if raw else None),
        getattr(db, "briefing_runtime_dir", None),
    ]
    for candidate in candidates:
        if isinstance(candidate, str) and os.path.isfile(candidate):
            return candidate
    return None


def _report_text(report, data):
    """把一份报告拍平成可检索文本：逐条 insight 保留出处剧集与时间戳。"""
    lines = []
    period = (report.get("period") or {}).get("label") or report.get("title") or ""
    mode = report.get("mode") or ""
    if period:
        lines.append(f"【{period} · {mode} 报告】")
    for section in data.get("sections") or []:
        for item in section.get("items") or []:
            title = (item.get("title") or "").strip()
            text = (item.get("text") or "").strip()
            source = (item.get("source_title") or item.get("feed") or "").strip()
            stamp = ""
            if item.get("start") is not None:
                seconds = int(item["start"])
                stamp = f" @{seconds // 60:02d}:{seconds % 60:02d}"
            if text:
                prefix = f"《{source}》{stamp}：" if source else ""
                lines.append((f"{title}：" if title else "") + prefix + text)
    return "\n\n".join(lines)


_report_file_cache = {}  # path -> (mtime, text_hash)：搜索高频调用，文件没变就不重读


def ensure_report_index(db, force=False):
    """把 briefing_reports 拍平成 chunk 入 transcript_chunks（doc_type=briefing）。

    幂等：文件 mtime 未变直接跳过读取；变了才读全文、比哈希。返回新建 chunk 数。
    """
    reports = list(db.briefing_reports.find({}))
    created = 0
    for report in reports:
        path = _runtime_path(db, report)
        if not path:
            continue
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        cached = _report_file_cache.get(path)
        if not force and cached and cached[0] == mtime:
            continue
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as error:
            logger.warning("报告文件读取失败 %s: %s", path, error)
            continue
        text = _report_text(report, data)
        if not text.strip():
            _report_file_cache[path] = (mtime, None)
            continue
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
        _report_file_cache[path] = (mtime, digest)
        existing = db.transcript_chunks.find_one({"doc_type": "briefing", "doc_id": report["report_id"]}, {"text_hash": 1})
        if not force and existing and existing.get("text_hash") == digest:
            continue
        # 复用 chunk 切分：按 1200 字滑窗
        from .transcript_chunk_service import _chunk_text

        period = (report.get("period") or {})
        published = period.get("end") or ""
        db.transcript_chunks.delete_many({"doc_type": "briefing", "doc_id": report["report_id"]})
        for index, chunk in enumerate(_chunk_text(text)):
            if not chunk["text"].strip():
                continue
            db.transcript_chunks.insert_one({
                "chunk_id": hashlib.sha1(f"briefing:{report['report_id']}:{index}".encode()).hexdigest()[:20],
                "episode_id": None,
                "episode_id_str": None,
                "doc_type": "briefing",
                "doc_id": report["report_id"],
                "doc_mode": report.get("mode") or "",
                "title": period.get("label") or report.get("title") or "",
                "feed": f"{report.get('mode') or ''}报告",
                "published": published,
                "start": None,
                "end": None,
                "text": chunk["text"],
                "text_hash": digest,
                "ordinal": index,
            })
            created += 1
    return created


# ---- 单篇解读（episode-analysis）入索引 ----

ANALYSIS_RUNTIME_DIR = os.path.join(BRIEFING_RUNTIME_DIR, "episode-analysis")
_analysis_file_cache = {}  # path -> (mtime, text_hash)


def _as_text(value):
    if isinstance(value, dict):
        return str(value.get("quote") or value.get("text") or value.get("title") or "").strip()
    if isinstance(value, list):
        return " ".join(_as_text(item) for item in value if _as_text(item)).strip()
    return str(value or "").strip()


def _analysis_text(record):
    """把一份单篇解读拍平成可检索文本；保留观点、条件、原话与时间戳。"""
    lines = []
    takeaway = _as_text(record.get("takeaway"))
    if takeaway:
        lines.append(f"【导读】{takeaway}")
    for point in record.get("points") or []:
        title = _as_text(point.get("title"))
        meaning = _as_text(point.get("meaning"))
        boundary = _as_text(point.get("boundary"))
        quote = _as_text(point.get("quote"))
        start = point.get("start")
        stamp = ""
        if start is not None:
            seconds = int(start)
            stamp = f" @{seconds // 60:02d}:{seconds % 60:02d}"
        parts = [part for part in (title, meaning, f"条件：{boundary}" if boundary else "", f"原话：{quote}" if quote else "") if part]
        if parts:
            lines.append("：".join(parts[:1]) + " " + " ".join(parts[1:]) + stamp)
    for quote in record.get("quotes") or []:
        text = _as_text(quote.get("quote") or quote.get("text") or quote)
        if text:
            lines.append(f"原话：{text}")
    for concept in record.get("concepts") or []:
        title = _as_text(concept.get("title"))
        meaning = _as_text(concept.get("meaning") or concept.get("text") or concept)
        if title or meaning:
            lines.append(f"概念：{title} {meaning}".strip())
    return "\n\n".join(lines)


def ensure_analysis_index(db, force=False):
    """把 briefing-reports/episode-analysis/*.json 入 transcript_chunks（doc_type=episode_analysis）。"""
    from .transcript_chunk_service import _chunk_text

    if not os.path.isdir(ANALYSIS_RUNTIME_DIR):
        return 0
    created = 0
    for name in sorted(os.listdir(ANALYSIS_RUNTIME_DIR)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(ANALYSIS_RUNTIME_DIR, name)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        cached = _analysis_file_cache.get(path)
        if not force and cached and cached[0] == mtime:
            continue
        try:
            with open(path, encoding="utf-8") as handle:
                record = json.load(handle)
        except (OSError, ValueError):
            continue
        text = _analysis_text(record)
        if not text.strip():
            _analysis_file_cache[path] = (mtime, None)
            continue
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
        _analysis_file_cache[path] = (mtime, digest)
        source = record.get("source") or {}
        doc_id = record.get("analysis_key") or record.get("id") or name[:-5]
        existing = db.transcript_chunks.find_one({"doc_type": "episode_analysis", "doc_id": doc_id}, {"text_hash": 1})
        if not force and existing and existing.get("text_hash") == digest:
            continue
        db.transcript_chunks.delete_many({"doc_type": "episode_analysis", "doc_id": doc_id})
        for index, chunk in enumerate(_chunk_text(text)):
            if not chunk["text"].strip():
                continue
            db.transcript_chunks.insert_one({
                "chunk_id": hashlib.sha1(f"episode_analysis:{doc_id}:{index}".encode()).hexdigest()[:20],
                "doc_type": "episode_analysis",
                "index_version": 2,
                "episode_id": source.get("episode_id"),
                "episode_id_str": str(source.get("episode_id") or ""),
                "doc_id": doc_id,
                "title": source.get("title") or record.get("label") or "",
                "feed": source.get("feed") or "",
                "published": str(source.get("published") or "")[:10],
                "start": chunk.get("start"),
                "end": chunk.get("end"),
                "text": chunk["text"],
                "text_hash": digest,
                "ordinal": index,
            })
            created += 1
    return created


# ---- 日报入索引 ----

_daily_index_cache = {}  # date -> updated_at/digest


def _daily_text(report):
    edition = (report.get("editions") or {}).get("beta1") or {}
    if edition.get("status") != "ready" or not edition.get("items"):
        return ""
    lines = [edition.get("headline") or "", edition.get("summary") or ""]
    for item in edition["items"]:
        parts = [item.get("title"), item.get("finding"), item.get("why_it_matters")]
        source = item.get("source") or {}
        attribution = " · ".join(value for value in (source.get("feed"), source.get("title")) if value)
        if attribution:
            parts.append(f"来源节目：{attribution}")
        if item.get("evidence_verified"):
            evidence = item.get("evidence")
            if evidence:
                label = {"transcript": "文稿摘录", "show_notes": "节目简介摘录"}.get(item.get("evidence_kind"), "材料摘录")
                parts.append(f"{label}：{evidence}")
        lines.append("；".join(str(part).strip() for part in parts if part))
    return "\n\n".join(line for line in lines if line)


def ensure_daily_index(db, force=False):
    """索引发现日报（doc_type=daily）。"""
    from .transcript_chunk_service import _chunk_text

    created = 0
    for report in db.daily_reports.find({"schema": 2}):
        date = report.get("date") or ""
        if not date:
            continue
        text = _daily_text(report)
        if not text.strip():
            db.transcript_chunks.delete_many({"doc_type": "daily", "doc_id": f"daily:{date}"})
            _daily_index_cache.pop(date, None)
            continue
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
        doc_id = f"daily:{date}"
        cached = _daily_index_cache.get(date)
        if not force and cached == digest:
            continue
        existing = db.transcript_chunks.find_one({"doc_type": "daily", "doc_id": doc_id}, {"text_hash": 1})
        if not force and existing and existing.get("text_hash") == digest:
            _daily_index_cache[date] = digest
            continue
        db.transcript_chunks.delete_many({"doc_type": "daily", "doc_id": doc_id})
        for index, chunk in enumerate(_chunk_text(text)):
            if not chunk["text"].strip():
                continue
            db.transcript_chunks.insert_one({
                "chunk_id": hashlib.sha1(f"daily:{date}:{index}".encode()).hexdigest()[:20],
                "doc_type": "daily",
                "index_version": 2,
                "episode_id": None,
                "episode_id_str": "",
                "doc_id": doc_id,
                "title": f"{date} 日报",
                "feed": "日报",
                "published": date,
                "start": None,
                "end": None,
                "text": chunk["text"],
                "text_hash": digest,
                "ordinal": index,
            })
            created += 1
        _daily_index_cache[date] = digest
    return created


# ---- 单集上下文：主人翁（人物卡）与要点摘要 ----

def _transcript_head_tail(db, episode_id, limit=MAX_DIGEST_PROMPT_CHARS):
    transcript = db.transcripts.find_one({"episode_id": episode_id})
    text = (transcript or {}).get("text") or ""
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + "\n……\n" + text[-half:]


def _llm_json(prompt):
    from .llm_client import get_llm_client

    client = get_llm_client(task="briefing")
    result = client.chat(messages=[{"role": "user", "content": prompt}], json_mode=True)
    return json.loads(result["content"])


def extract_people(db, episode, transcript_text):
    """LLM 从文稿开头抽取本集人物（主播/嘉宾/被提及者）；结果缓存到 episode.qa_people。"""
    prompt = (
        "以下是一期播客转录稿的开头。请抽取本集的\"主人翁\"：主播与嘉宾（真人名优先，"
        "带身份/机构），最多 5 人。只输出JSON："
        '{"people": [{"name": "人名", "role": "一句话身份", "type": "host|guest"}]}\n\n'
        f"标题：{episode.get('title', '')}\n\n文稿：\n{transcript_text[:MAX_PEOPLE_PROMPT_CHARS]}"
    )
    try:
        data = _llm_json(prompt)
        people = [p for p in (data.get("people") or []) if p.get("name")]
    except Exception as error:
        logger.warning("人物抽取失败: %s", error)
        people = []
    db.episodes.update_one({"_id": episode["_id"]}, {"$set": {
        "qa_people": people, "qa_people_at": datetime.utcnow(),
    }})
    return people


def generate_digest(db, episode, transcript_text):
    """本集要点：已有 AI 摘要直接复用其开头；否则 LLM 现生成 5 条要点并缓存。"""
    summary = db.summaries.find_one({"episode_id": episode["_id"]})
    if summary and (summary.get("content") or "").strip():
        content = re.sub(r"\s+", " ", summary["content"]).strip()
        digest = content[:600] + ("…" if len(content) > 600 else "")
        db.episodes.update_one({"_id": episode["_id"]}, {"$set": {"qa_digest": digest}})
        return digest
    prompt = (
        "用中文给这期播客写 5 条要点摘要（每条一行、以动词或名词开头、具体含数字与人名）。"
        "只输出以换行分隔的要点，不要序号与其他解释。\n\n"
        f"标题：{episode.get('title', '')}\n\n文稿（节选）：\n{_transcript_head_tail(db, episode['_id'])}"
    )
    try:
        from .llm_client import get_llm_client

        client = get_llm_client(task="briefing")
        result = client.chat(messages=[{"role": "user", "content": prompt}], json_mode=False)
        digest = ((result or {}).get("content") or "").strip()
    except Exception as error:
        logger.warning("要点生成失败: %s", error)
        digest = ""
    if digest:
        db.episodes.update_one({"_id": episode["_id"]}, {"$set": {"qa_digest": digest}})
    return digest


def episode_context(db, episode_id, refresh=False):
    """单集问答上下文：主人翁人物卡 + 要点摘要。带缓存，refresh 强制重算。"""
    from bson import ObjectId

    episode = db.episodes.find_one({"_id": ObjectId(episode_id)}) if ObjectId.is_valid(episode_id) else None
    if not episode:
        raise ValueError("Episode not found")

    # 声纹分离结果优先（local_spk 转写存的真名映射），LLM 抽取兜底
    speaker_names = {k: v for k, v in (episode.get("speaker_names") or {}).items() if v}
    people = None
    if not refresh:
        cached = episode.get("qa_people")
        if isinstance(cached, list) and cached:
            people = cached
        elif speaker_names:
            people = [{"name": name, "role": label.replace("Speaker", "说话人"), "type": "speaker"} for label, name in speaker_names.items()]
    if people is None:
        transcript = db.transcripts.find_one({"episode_id": episode["_id"]}) or {}
        text = (transcript.get("text") or "")
        if speaker_names:
            people = [{"name": name, "role": label.replace("Speaker", "说话人"), "type": "speaker"}
                      for label, name in speaker_names.items()]
            db.episodes.update_one({"_id": episode["_id"]}, {"$set": {"qa_people": people}})
        elif text:
            people = extract_people(db, episode, text)
        else:
            people = []

    digest = (episode.get("qa_digest") or "") if not refresh else ""
    if not digest:
        transcript = db.transcripts.find_one({"episode_id": episode["_id"]}) or {}
        if (transcript.get("text") or "").strip():
            digest = generate_digest(db, episode, transcript["text"])
        else:
            digest = ""
    return {"people": people, "digest": digest}
