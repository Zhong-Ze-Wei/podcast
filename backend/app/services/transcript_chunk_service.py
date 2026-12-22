# -*- coding: utf-8 -*-
"""把转录文稿切成可检索的 chunk，并做关键词检索。

这是"把真实信息投影给问答"的地基：
- 每期文稿按时间轴切成 ~1200 字、带 200 字重叠的 chunk；
- 每个 chunk 记录 episode_id / 标题 / 节目 / start / end / text_hash；
- 检索时按查询词命中次数 + 标题权重 + 整句短语加成排序。
后续可以在这个结构上换 BM25 / embedding，不影响上层问答。
"""
import hashlib
import re

INDEX_VERSION = 2
MAX_CHUNK_CHARS = 820      # 硬上限（留出 join 空格余量，实际 chunk ≤ ~880 字）
OVERLAP_CHARS = 120
CHUNK_CHARS = MAX_CHUNK_CHARS  # 兼容旧导入名
OVERLAP_CHARS = OVERLAP_CHARS

_TOKEN = re.compile(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]+")
STOPWORDS = {"the", "and", "for", "with", "that", "this", "what", "how", "why", "are", "was", "you", "我们", "什么", "怎么", "如何", "可以"}


def query_terms(query):
    """查询分词：英文/数字按词，中文按 2 字滑窗；去重保序。"""
    query = (query or "").lower()
    terms = []
    for token in _TOKEN.findall(query):
        if re.fullmatch(r"[\u4e00-\u9fff]+", token):
            if len(token) <= 2:
                terms.append(token)
            else:
                terms.extend(token[i:i + 2] for i in range(len(token) - 1))
        elif token not in STOPWORDS:
            terms.append(token)
    seen = set()
    return [term for term in terms if not (term in seen or seen.add(term))]


def _split_long_text(text, limit=MAX_CHUNK_CHARS):
    """把长文本按句切分，并保证每片长度不超过 limit（超长句硬切）。"""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    parts = re.split(r"(?<=[。！？!?；;\.])\s*", text)
    pieces = []
    for part in parts or [text]:
        part = part.strip()
        while len(part) > limit:
            pieces.append(part[:limit])
            part = part[limit:]
        if part:
            pieces.append(part)
    return pieces


def _units_from_segments(segments):
    """把字幕片段拆成不超过上限的原子单元，并保留起止时间。"""
    units = []
    for segment in segments or []:
        text = re.sub(r"\s+", " ", (segment.get("text") or "")).strip()
        if not text:
            continue
        start = segment.get("start")
        end = segment.get("end")
        if len(text) <= MAX_CHUNK_CHARS:
            units.append({"text": text, "start": start, "end": end})
            continue
        pieces = _split_long_text(text)
        total = len(text)
        offset = 0
        for piece in pieces:
            ratio_start = offset / total if total else 0
            ratio_end = (offset + len(piece)) / total if total else 1
            unit_start = start + (end - start) * ratio_start if isinstance(start, (int, float)) and isinstance(end, (int, float)) else start
            unit_end = start + (end - start) * ratio_end if isinstance(start, (int, float)) and isinstance(end, (int, float)) else end
            units.append({"text": piece, "start": round(unit_start, 3) if isinstance(unit_start, float) else unit_start,
                          "end": round(unit_end, 3) if isinstance(unit_end, float) else unit_end})
            offset += len(piece)
    return units


def _build_chunk(units):
    return {
        "text": " ".join(unit["text"] for unit in units).strip(),
        "start": units[0].get("start"),
        "end": units[-1].get("end"),
    }


def _chunk_segments(segments):
    """按句打包到 <=MAX_CHUNK_CHARS；块间保留约 OVERLAP_CHARS 的重叠。"""
    units = _units_from_segments(segments)
    chunks, current, chars = [], [], 0
    for unit in units:
        extra = 1 if current else 0  # join 时的空格
        if current and chars + extra + len(unit["text"]) > MAX_CHUNK_CHARS:
            chunks.append(_build_chunk(current))
            overlap, overlap_chars = [], 0
            for item in reversed(current):
                if overlap_chars + (1 if overlap else 0) + len(item["text"]) > OVERLAP_CHARS:
                    break
                overlap.insert(0, item)
                overlap_chars += len(item["text"]) + (1 if len(overlap) > 1 else 0)
            current, chars = overlap, overlap_chars
            # 重叠段 + 新单元仍可能超过硬上限：此时丢弃重叠，保证单块不超限
            if current and chars + 1 + len(unit["text"]) > MAX_CHUNK_CHARS:
                current, chars = [], 0
            extra = 1 if current else 0
        chars += len(unit["text"]) + extra
        current.append(unit)
    if current:
        chunk = _build_chunk(current)
        if not chunks or chunk["text"] not in chunks[-1]["text"]:
            chunks.append(chunk)
    return chunks


def _chunk_text(text):
    units = [{"text": piece, "start": None, "end": None} for piece in _split_long_text(text)]
    return _chunk_segments(units) if units else []


class TranscriptChunkService:
    _last_check = 0.0
    _check_interval = 60.0  # 秒：每次检索最多触发一次增量索引检查

    def __init__(self, db, owner_id=None):
        self.owner_id = owner_id
        self.db = db

    def ensure_index(self, force=False):
        feeds = {feed["_id"]: feed.get("title", "") for feed in self.db.feeds.find({}, {"title": 1})}
        episodes = {ep["_id"]: ep for ep in self.db.episodes.find({}, {"title": 1, "feed_id": 1, "published": 1, "language": 1})}
        created = 0
        for transcript in self.db.transcripts.find({}, {"episode_id": 1, "text": 1, "segments": 1, "language": 1}):
            from .transcript_quality_service import analyze_transcript, collapse_repeated_phrases

            text = transcript.get("text") or ""
            if not text.strip():
                continue
            episode_id = transcript.get("episode_id")
            episode = episodes.get(episode_id) or {}
            quality = analyze_transcript(text, episode.get("title", ""))
            segments = transcript.get("segments") or []
            if quality["status"] == "bad":
                if "repeated_phrases" in quality.get("flags", []):
                    cleaned = collapse_repeated_phrases(text)
                    cleaned_quality = analyze_transcript(cleaned, episode.get("title", ""))
                    if cleaned_quality["status"] == "ok":
                        text = cleaned
                        segments = []
                        quality = {**quality, "status": "ok", "cleaned": "repeated_phrases",
                                   "cleaned_length": len(cleaned)}
                    else:
                        self.db.transcripts.update_one({"_id": transcript["_id"]}, {"$set": {"quality": quality}})
                        self.db.transcript_chunks.delete_many({"episode_id": episode_id})
                        continue
                else:
                    self.db.transcripts.update_one({"_id": transcript["_id"]}, {"$set": {"quality": quality}})
                    self.db.transcript_chunks.delete_many({"episode_id": episode_id})
                    continue
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
            if not force and self.db.transcript_chunks.find_one({
                "episode_id": episode_id, "text_hash": digest,
                "doc_type": "episode", "index_version": INDEX_VERSION,
            }):
                continue
            chunks = _chunk_segments(segments) if segments else _chunk_text(text)
            # 无论旧版是否存在，重建时先清掉该集所有 chunk（含旧版本/无 doc_type 的）
            self.db.transcript_chunks.delete_many({"episode_id": episode_id})
            published = episode.get("published")
            published_text = published.strftime("%Y-%m-%d") if hasattr(published, "strftime") else (str(published)[:10] if published else "")
            for index, chunk in enumerate(chunks):
                if not chunk["text"].strip():
                    continue
                doc = {
                    "chunk_id": hashlib.sha1(f"{episode_id}:{index}:{chunk['text']}".encode()).hexdigest()[:20],
                    "doc_type": "episode",
                    "index_version": INDEX_VERSION,
                    "episode_id": episode_id,
                    "episode_id_str": str(episode_id),
                    "title": episode.get("title", ""),
                    "feed": feeds.get(episode.get("feed_id"), ""),
                    "published": published_text,
                    "language": transcript.get("language") or episode.get("language") or "",
                    "start": chunk.get("start"),
                    "end": chunk.get("end"),
                    "text": chunk["text"],
                    "text_hash": digest,
                    "ordinal": index,
                }
                self.db.transcript_chunks.insert_one(doc)
                created += 1
        return created

    def stats(self):
        chunks = self.db.transcript_chunks.count_documents({})
        episode_chunks = self.db.transcript_chunks.count_documents({"doc_type": "episode"})
        report_chunks = self.db.transcript_chunks.count_documents({"doc_type": "briefing"})
        analysis_chunks = self.db.transcript_chunks.count_documents({"doc_type": "episode_analysis"})
        daily_chunks = self.db.transcript_chunks.count_documents({"doc_type": "daily"})
        episodes = len({doc["episode_id"] for doc in self.db.transcript_chunks.find({"doc_type": "episode"}, {"episode_id": 1})})
        oversized = sum(1 for doc in self.db.transcript_chunks.find({}, {"text": 1}) if len(doc.get("text") or "") > 900)
        return {"chunks": chunks, "episode_chunks": episode_chunks, "briefing_chunks": report_chunks,
                "analysis_chunks": analysis_chunks, "daily_chunks": daily_chunks, "episodes": episodes, "oversized_chunks": oversized,
                "max_chunk_chars": MAX_CHUNK_CHARS, "index_version": INDEX_VERSION}

    def _ensure_ready(self):
        """索引为空时建全量；已有索引时每分钟做一次增量检查，让新转录的节目可被检索。"""
        import time

        if not self.db.transcript_chunks.find_one({}):
            self.ensure_index()
            type(self)._last_check = time.time()
            return
        now = time.time()
        if now - type(self)._last_check >= type(self)._check_interval:
            type(self)._last_check = now
            self.ensure_index()

    def _search_filter(self, episode_id=None, doc_type=None, issue=None):
        self._ensure_ready()
        from .qa_documents_service import ensure_analysis_index, ensure_daily_index, ensure_report_index

        if not episode_id and doc_type in (None, "briefing"):
            ensure_report_index(self.db)
        if doc_type in (None, "episode_analysis") and not episode_id:
            ensure_analysis_index(self.db)
        if not episode_id and doc_type in (None, "daily"):
            ensure_daily_index(self.db)

        filters = {}
        if episode_id:
            filters["episode_id_str"] = str(episode_id)
        if doc_type:
            filters["doc_type"] = doc_type
        if doc_type == "daily" and issue:
            filters["doc_id"] = f"daily:{issue['start']}"
        if doc_type == "briefing" or (not doc_type and not episode_id and self.owner_id is not None):
            from .briefing_store import visible_report_owners

            reports_scope = {}
            if self.owner_id is not None:
                reports_scope["owner_id"] = {"$in": visible_report_owners(self.owner_id)}
            if doc_type == "briefing" and issue:
                reports_scope.update({"period.type": issue["type"], "period.start": issue["start"]})
            visible_ids = [row["report_id"] for row in self.db.briefing_reports.find(reports_scope, {"report_id": 1})]
            if doc_type == "briefing":
                filters["doc_id"] = {"$in": visible_ids}
            else:
                filters["$or"] = [
                    {"doc_type": {"$ne": "briefing"}},
                    {"doc_type": "briefing", "doc_id": {"$in": visible_ids}},
                ]
        return filters

    @staticmethod
    def _search_result(chunk, score=0, snippet=None):
        text = chunk.get("text") or ""
        return {
            "chunk_id": chunk.get("chunk_id"),
            "episode_id": chunk.get("episode_id_str") or (str(chunk["episode_id"]) if chunk.get("episode_id") else None),
            "doc_type": chunk.get("doc_type") or "episode",
            "doc_id": chunk.get("doc_id"),
            "doc_mode": chunk.get("doc_mode"),
            "title": chunk.get("title", ""),
            "feed": chunk.get("feed", ""),
            "published": chunk.get("published"),
            "snippet": snippet if snippet is not None else text[:220].strip(),
            "text": text,
            "score": score,
            "start": chunk.get("start"),
            "end": chunk.get("end"),
        }

    def scoped_passages(self, limit, episode_id=None, doc_type=None, issue=None):
        if not (episode_id or issue):
            return []
        filters = self._search_filter(episode_id, doc_type, issue)
        rows = self.db.transcript_chunks.find(filters).sort([("ordinal", 1), ("chunk_id", 1)]).limit(limit)
        return [self._search_result(row) for row in rows]

    def search(self, query, limit=20, episode_id=None, doc_type=None, published_from=None, published_to=None, title_contains=None, issue=None):
        """BM25 关键词检索；支持单集、文档轨道与发布日期范围过滤。"""
        import math
        from collections import Counter

        terms = query_terms(query)
        if not terms:
            return []
        scope_filter = self._search_filter(episode_id, doc_type, issue)
        if title_contains:
            scope_filter["title"] = {"$regex": re.escape(str(title_contains)), "$options": "i"}
        if not issue and (published_from or published_to):
            date_filter = {}
            if published_from:
                date_filter["$gte"] = str(published_from)
            if published_to:
                date_filter["$lte"] = str(published_to)
            scope_filter["published"] = date_filter

        phrase = (query or "").strip().lower()
        chunks = list(self.db.transcript_chunks.find(scope_filter or {}))
        if not chunks:
            return []
        docs, doc_freq = [], Counter()
        total_length = 0
        for chunk in chunks:
            text = chunk.get("text") or ""
            if not text:
                continue
            low = text.lower()
            total_length += len(text)
            counts = {term: low.count(term) for term in terms}
            counts = {term: count for term, count in counts.items() if count}
            if not counts:
                continue
            for term in counts:
                doc_freq[term] += 1
            docs.append((chunk, text, low, len(text), counts))
        if not docs:
            return []
        total_docs = max(1, len(chunks))
        avg_length = total_length / total_docs
        k1, b = 1.5, 0.75
        results = []
        for chunk, text, low, length, counts in docs:
            score = 0.0
            for term, count in counts.items():
                freq = doc_freq.get(term, 0)
                idf = math.log((total_docs - freq + 0.5) / (freq + 0.5) + 1)
                score += idf * (count * (k1 + 1)) / (count + k1 * (1 - b + b * length / max(avg_length, 1)))
            title_low = (chunk.get("title") or "").lower()
            score += 2.0 * sum(1 for term in terms if term in title_low)
            if len(phrase) >= 4 and phrase in low:
                score += 5.0
            first = min((low.find(term) for term in terms if low.find(term) >= 0), default=0)
            start_char = max(0, first - 100)
            snippet = re.sub(r"\s+", " ", text[start_char:first + 220]).strip()
            results.append(self._search_result(chunk, round(score, 4), ("…" if start_char > 0 else "") + snippet + "…"))
        results.sort(key=lambda row: row["score"], reverse=True)
        return results[:limit]
