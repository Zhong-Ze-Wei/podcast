# -*- coding: utf-8 -*-
"""按香港自然日编辑发现日报。共享订阅库，个人阅读进度独立。"""
import hashlib
import html
import json
import logging
import re
import threading
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
from difflib import SequenceMatcher
from uuid import uuid4

from flask import has_app_context
from pymongo.errors import DuplicateKeyError

from .ai_control import is_ai_analysis_enabled

logger = logging.getLogger(__name__)

HONG_KONG = timezone(timedelta(hours=8))

EDITIONS = {
    "beta1": {
        "name": "发现日报", "english": "Discovery Brief", "layout": "discovery",
        "tagline": "昨天有哪些值得记住的新发现",
    },

}

MAX_MATERIAL_CHARS = 9000
MAX_EPISODES = 24


def _plain(value, limit=None):
    if not isinstance(value, str):
        return ""
    text = re.sub(r"<[^>]+>", " ", value or "")
    text = re.sub(r"\s+", " ", text).strip()
    if limit and len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def _description(episode):
    for key in ("summary", "content", "description"):
        value = episode.get(key)
        if isinstance(value, str):
            text = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", html.unescape(value), flags=re.S | re.I)
            text = _plain(re.sub(r"https?://[^\s<>]+", " ", text))
            if text:
                return text
    return ""


def _seconds(value):
    try:
        duration = int(value)
    except (ValueError, TypeError, OverflowError):
        return 0
    return duration if 0 < duration < 10**8 else 0


def _enabled(db):
    if has_app_context():
        return is_ai_analysis_enabled()
    config = db.settings.find_one({"_id": "ai_analysis"}) or {}
    return bool(config.get("enabled", True))


def _as_hk(value):
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc).astimezone(HONG_KONG) if parsed.tzinfo is None else parsed.astimezone(HONG_KONG)
    except (OverflowError, ValueError, TypeError):
        return None


def default_report_date(now=None):
    """日报默认看"前一天"（香港时间）。"""
    now = _as_hk(now or datetime.now(HONG_KONG))
    return (now.date() - timedelta(days=1)).isoformat()


def _usable_notes(notes):
    """An upstream error, empty response or malformed cache entry must be retried."""
    if not isinstance(notes, dict):
        return False
    found = False
    for key, field in (("findings", "claim"), ("opinions", "stance"), ("signals", "thread")):
        rows = notes.get(key)
        if rows is None:
            continue
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            return False
        found |= any(isinstance(row.get(field), str) and bool(row[field].strip()) for row in rows)
    return found


def _empty_notes(notes):
    # Three empty arrays are a valid editorial decision, unlike a failed request.
    return isinstance(notes, dict) and all(notes.get(k) == [] for k in ("findings", "opinions", "signals"))


class ReportBusy(Exception):
    """A manual generation or an automatic run already owns this date."""


@contextmanager
def _publication_slot(db, target):
    # The existing _id index arbitrates competing upserts, including across restarts.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    token = uuid4().hex
    slots = db.daily_report_runs
    try:
        slots.update_one(
            {"_id": target, "$or": [{"lease_until": {"$exists": False}}, {"lease_until": {"$lte": now}}]},
            {"$set": {"lease_until": now + timedelta(hours=2), "owner": token}},
            upsert=True,
        )
    except DuplicateKeyError as error:
        raise ReportBusy from error
    key = {"_id": target, "owner": token}
    try:
        yield key
    finally:
        slots.update_one(key, {"$unset": {"lease_until": "", "owner": ""}})


class DailyReportService:
    def __init__(self, db):
        self.db = db

    # ------------------------------------------------------------------
    # 取材
    # ------------------------------------------------------------------
    def _feed_titles(self):
        return {feed["_id"]: _plain(feed.get("title")) for feed in self.db.feeds.find({}, {"title": 1})}

    def _episode_material(self, episode, feed_titles):
        transcript = self.db.transcripts.find_one(
            {"episode_id": episode["_id"]}, {"text": 1}
        )
        text = _plain((transcript or {}).get("text") or "")
        summary = _description(episode)
        title = _plain(episode.get("title"))
        quality = None
        if text:
            from .transcript_quality_service import analyze_transcript

            quality = analyze_transcript(text, title)
            if quality["status"] == "bad":
                text = ""  # 坏稿不进日报，退回简介
        if not text and not summary:
            return None
        local = _as_hk(episode.get("published"))
        body = text[:MAX_MATERIAL_CHARS] if text else summary[:MAX_MATERIAL_CHARS]
        return {
            "episode_id": str(episode["_id"]),
            "title": title,
            "feed": feed_titles.get(episode.get("feed_id"), ""),
            "published": local.isoformat() if local else "",
            "time": local.strftime("%H:%M") if local else "",
            "duration": _seconds(episode.get("duration")),
            "summary": summary[:1200],
            "body": body,
            "has_transcript": bool(text),
            "quality": quality,
            "text_hash": hashlib.sha256((text or summary).encode("utf-8")).hexdigest(),
        }

    def day_episodes(self, target, feeds, *, through=None):
        """The live reader and the nightly editor must agree on local midnight."""
        day_start = datetime.combine(datetime.fromisoformat(target).date(), time.min, tzinfo=HONG_KONG)
        day_end = day_start + timedelta(days=1)
        # Mongo stores BSON dates as UTC. Also accept older ISO strings.
        query = {"feed_id": {"$in": list(feeds)}, "$or": [
            {"published": {"$gte": day_start.astimezone(timezone.utc).replace(tzinfo=None),
                           "$lt": day_end.astimezone(timezone.utc).replace(tzinfo=None)}},
            # ISO values with an offset can fall on an adjacent local day.
            {"published": {"$type": "string", "$gte": (day_start.date() - timedelta(days=1)).isoformat(),
                           "$lt": (day_end.date() + timedelta(days=1)).isoformat()}},
        ]}
        fields = {"feed_id": 1, "published": 1, "title": 1, "duration": 1, "summary": 1, "content": 1,
                  "description": 1}
        for episode in self.db.episodes.find(query, fields):
            local = _as_hk(episode.get("published"))
            if local is None or not (day_start <= local < day_end):
                continue
            if through is None or local <= through:
                yield local, episode

    def collect(self, date_str=None, max_episodes=MAX_EPISODES):
        target = date_str or default_report_date()
        feeds = self._feed_titles()
        materials = []
        for _, episode in self.day_episodes(target, feeds):
            material = self._episode_material(episode, feeds)
            if material:
                materials.append(material)
        materials.sort(key=lambda item: item["published"], reverse=True)
        return target, materials[:max_episodes]

    # ------------------------------------------------------------------
    # LLM 工具
    # ------------------------------------------------------------------
    def _chat_json(self, prompt):
        from .llm_client import get_llm_client

        client = get_llm_client(task="briefing")
        result = client.chat(messages=[{"role": "user", "content": prompt}], json_mode=True)
        content = (result or {}).get("content") or ""
        content = re.sub(r"^```(?:json)?|```$", "", content.strip(), flags=re.M).strip()
        return json.loads(content)

    def _episode_notes(self, material):
        """逐集资料卡片：三类信息 + 原文证据；按内容哈希缓存。"""
        cache_key = hashlib.sha256(f"{material['episode_id']}:{material['text_hash']}".encode()).hexdigest()[:24]
        cached = self.db.daily_notes.find_one({"key": cache_key})
        if cached and (_usable_notes(cached.get("notes")) or _empty_notes(cached.get("notes"))):
            return cached["notes"]
        prompt = (
            "你在为中文播客日报做资料卡片。只依据下面这一期节目的材料，提取三类信息：\n"
            "1) findings：明确的新事实、数据、产品发布、研究结论（claim 一句话结论；evidence 必须是材料中连续原文；why 为什么重要）\n"
            "2) opinions：说话人的明确观点/判断/预测（speaker 说话人如无法确定写 unknown；stance 观点；evidence 原文；topic 议题）\n"
            "3) signals：值得后续追踪的线索、未解决问题（thread 线索；new_development 昨天的新进展；open_question 待回答的问题）\n"
            "要求：严格基于材料，不要发明；evidence 必须逐字摘自材料；没有就返回空数组。\n"
            "只输出 JSON：{\"findings\":[{\"claim\":\"\",\"evidence\":\"\",\"why\":\"\"}],"
            "\"opinions\":[{\"speaker\":\"\",\"stance\":\"\",\"evidence\":\"\",\"topic\":\"\"}],"
            "\"signals\":[{\"thread\":\"\",\"new_development\":\"\",\"open_question\":\"\"}]}\n\n"
            f"节目：{material['feed']} · {material['title']}\n材料：\n{material['body']}"
        )
        try:
            notes = self._chat_json(prompt)
        except Exception as error:
            logger.warning("日报资料卡片失败 (%s)", type(error).__name__)
            return None
        if not _usable_notes(notes) and not _empty_notes(notes):
            return None
        self.db.daily_notes.update_one(
            {"key": cache_key},
            {"$set": {"key": cache_key, "episode_id": material["episode_id"], "notes": notes,
                      "updated_at": datetime.utcnow()}},
            upsert=True,
        )
        return notes or {}

    def _source_map(self, materials):
        return {item["episode_id"]: {"episode_id": item["episode_id"], "title": item["title"],
                                     "feed": item["feed"], "time": item["time"]} for item in materials}

    def _notes_context(self, materials, notes_by_episode):
        lines = []
        for material in materials:
            notes = notes_by_episode.get(material["episode_id"]) or {}
            block = [f"《{material['title']}》（{material['feed']} {material['time']}，id={material['episode_id']}）"]
            for finding in notes.get("findings") or []:
                block.append(f"- 发现：{finding.get('claim','')} | 证据：{finding.get('evidence','')} | 意义：{finding.get('why','')}")
            for opinion in notes.get("opinions") or []:
                block.append(f"- 观点：{opinion.get('speaker','unknown')}：{opinion.get('stance','')}（{opinion.get('topic','')}）| 证据：{opinion.get('evidence','')}")
            for signal in notes.get("signals") or []:
                block.append(f"- 线索：{signal.get('thread','')} | 新进展：{signal.get('new_development','')} | 待答：{signal.get('open_question','')}")
            if len(block) > 1:
                lines.append("\n".join(block))
        return "\n\n".join(lines)

    # ------------------------------------------------------------------
    # 编辑发现日报
    # ------------------------------------------------------------------
    def _synthesize(self, edition, materials, notes_by_episode):
        context = self._notes_context(materials, notes_by_episode)
        sources = self._source_map(materials)
        source_lines = "\n".join(f"- id={item['episode_id']}：{item['title']}（{item['feed']}）" for item in materials)
        common = (
            "你是一名严肃的中文播客日报主编。所有内容必须来自下面给定的资料卡片，不得编造；"
            "每条内容必须带来源 id（从来源清单里选）和原文证据。输出必须是 JSON。\n\n"
            f"来源清单：\n{source_lines}\n\n资料卡片：\n{context}\n\n"
        )
        prompt = common + (
            "请编辑《发现日报》：选出昨天最值得记住的 5-8 个新发现。"
            "合并重复、按重要性排序。每条必须有：title（短标题）、finding（一句话结论）、why_it_matters（为什么重要）、"
            "evidence（原文证据）、episode_id（来源）、confidence（high/medium/low）。"
            "只输出：{\"headline\":\"\",\"summary\":\"\",\"items\":[{\"title\":\"\",\"finding\":\"\",\"why_it_matters\":\"\",\"evidence\":\"\",\"episode_id\":\"\",\"confidence\":\"\"}]}"
        )
        data = self._chat_json(prompt)
        if not isinstance(data, dict):
            raise ValueError("模型未返回有效 JSON")
        materials_by_id = {item["episode_id"]: item for item in materials}

        def evidence_ok(evidence, episode_id):
            """核对引文是否真在原文里，防止模型编造/拼接引文。"""
            source = materials_by_id.get(str(episode_id or "")) or {}
            haystack = _plain(f"{source.get('body','')} {source.get('summary','')}").lower()
            needle = _plain(evidence or "").lower()
            return bool(needle) and needle in haystack

        def enrich(item):
            episode_id = str(item.get("episode_id") or "")
            item["source"] = sources.get(episode_id, {})
            item["evidence_verified"] = isinstance(item.get("evidence"), str) and evidence_ok(item["evidence"], episode_id)
            for position in item.get("positions") or []:
                position["evidence_verified"] = evidence_ok(position.get("evidence"), position.get("episode_id"))
            return item

        data["items"] = [enrich(item) for item in (data.get("items") or []) if isinstance(item, dict)]
        if edition == "beta1":
            self._repair_evidence(data, materials_by_id, evidence_ok)
            for item in data["items"]:
                if not item.get("evidence_verified"):
                    continue
                material = materials_by_id.get(str(item.get("episode_id") or "")) or {}
                quote = _plain(item["evidence"]).lower()
                item["evidence_kind"] = (
                    "transcript" if material.get("has_transcript") and quote in material.get("body", "").lower()
                    else "show_notes"
                )
        return data

    def _repair_evidence(self, data, materials_by_id, evidence_ok):
        """发现日报的引文最容易被模型改写：让模型回到原文逐字摘一句，再校验。"""
        entries = []
        for index, item in enumerate(data.get("items") or []):
            if item.get("evidence_verified"):
                continue
            entries.append({
                "index": str(index),
                "claim": f"{item.get('finding', '')} {item.get('why_it_matters', '')}".strip(),
                "episode_id": str(item.get("episode_id") or ""),
            })
        if not entries:
            return
        source_blocks = []
        for entry in entries:
            material = materials_by_id.get(entry["episode_id"]) or {}
            if not material:
                continue
            source_blocks.append(
                "[" + entry["index"] + "] 来源 id=" + entry["episode_id"]
                + "《" + material.get("title", "") + "》原文：\n" + material.get("body", "")[:4500]
            )
        lines = [
            "下面每一条日报发现都需要配一段原文证据。请从对应来源原文中逐字复制一句能支持该发现的原文，",
            "不得改写、不得拼接、不得重复。找不到就返回空字符串。只输出 JSON：",
            '{"evidences":[{"index":"0","evidence":""}]}',
            "",
        ]
        lines.extend("[" + entry["index"] + "] 发现：" + entry["claim"] for entry in entries)
        lines.append("")
        lines.append("来源原文：")
        lines.extend(source_blocks)
        prompt = "\n".join(lines)
        try:
            result = self._chat_json(prompt)
        except Exception:
            return
        if not isinstance(result, dict) or not isinstance(result.get("evidences"), list):
            return
        lookup = {str(row.get("index")): row["evidence"] for row in result["evidences"]
                  if isinstance(row, dict) and isinstance(row.get("evidence"), str)}
        for index, item in enumerate(data.get("items") or []):
            candidate = lookup.get(str(index))
            episode_id = str(item.get("episode_id") or "")
            if not item.get("evidence_verified") and candidate and evidence_ok(candidate, episode_id):
                item["evidence"] = candidate
                item["evidence_verified"] = True
                item["evidence_repaired"] = True


    @staticmethod
    def _norm(text):
        return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (text or "").lower())

    def _recent_signatures(self, days=7):
        signatures = []
        for report in self.db.daily_reports.find({"schema": 2}, {"date": 1, "editions": 1}).sort("date", -1).limit(days):
            for edition in [(report.get("editions") or {}).get("beta1") or {}]:
                for item in edition.get("items") or []:
                    text = " ".join(str(item.get(key, "")) for key in ("title", "finding", "topic", "thread", "why_it_matters", "tension"))
                    signature = self._norm(text)
                    if signature:
                        signatures.append(signature)
        return signatures

    def _quality_filter(self, edition, data, recent_signatures):
        """质量门槛：去空、去同日重复、标记与过去 7 天重复的旧闻。"""
        items = data.get("items") or []
        kept, seen = [], []
        dropped_empty = dropped_duplicate = 0
        for item in items:
            text = " ".join(str(item.get(key, "")) for key in ("title", "finding", "topic", "thread", "why_it_matters", "tension"))
            signature = self._norm(text)
            if not signature:
                dropped_empty += 1
                continue
            if any(SequenceMatcher(None, signature, other).ratio() > 0.9 for other in seen):
                dropped_duplicate += 1
                continue
            item["recurring"] = any(SequenceMatcher(None, signature, old).ratio() > 0.82 for old in recent_signatures)
            seen.append(signature)
            kept.append(item)
        data["items"] = kept
        data["quality"] = {
            "kept": len(kept), "dropped_empty": dropped_empty, "dropped_duplicate": dropped_duplicate,
            "recurring": sum(1 for item in kept if item.get("recurring")),
        }
        return data

    def _degraded(self, edition, materials):
        """AI 编辑失败时的降级条目：保留原节目标题与摘要，避免异常路径崩掉。"""
        sources = self._source_map(materials)
        items = []
        for item in materials[:6]:
            excerpt = _plain(item.get("summary") or item.get("body") or "", limit=180)
            items.append({
                "title": item.get("title", ""),
                "finding": excerpt or "请打开原节目查看详情。",
                "why_it_matters": "",
                "evidence": "",
                "episode_id": item["episode_id"],
                "source": sources.get(item["episode_id"], {}),
                "confidence": "low",
                "evidence_verified": False,
            })
        return {"items": items}

    def build(self, date_str=None, *, materials=None):
        if materials is None:
            target, materials = self.collect(date_str)
        else:
            target = date_str
        report = {
            "date": target,
            "schema": 2,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "episode_count": len(materials),
            "editions": {},
        }
        if not materials:
            for key, meta in EDITIONS.items():
                report["editions"][key] = {
                    "key": key, **meta, "status": "empty",
                    "headline": "这一天没有可用的节目材料",
                    "summary": "有节目文稿或摘要后，才能编辑这一期日报。",
                    "items": [],
                }
            return report

        notes_by_episode = {}
        failures = 0
        for material in materials:
            notes = self._episode_notes(material)
            if notes is None:
                failures += 1
                if failures >= 3:
                    break  # Stop spending the whole batch during an upstream outage.
                continue
            failures = 0
            if _usable_notes(notes):
                notes_by_episode[material["episode_id"]] = notes

        recent_signatures = self._recent_signatures()
        for key, meta in EDITIONS.items():
            try:
                if not notes_by_episode:
                    raise ValueError("资料卡片暂不可用")
                prepared = [item for item in materials if item["episode_id"] in notes_by_episode]
                data = self._quality_filter(key, self._synthesize(key, prepared, notes_by_episode), recent_signatures)
                report["editions"][key] = {
                    "key": key, **meta, "status": "ready" if data.get("items") else "empty",
                    "headline": data.get("headline", ""),
                    "summary": data.get("summary", ""),
                    "items": data.get("items", []),
                    "quality": data.get("quality"),
                }
            except Exception as error:
                logger.warning("日报 %s 生成失败 (%s)", key, type(error).__name__)
                report["editions"][key] = {
                    "key": key, **meta, "status": "degraded",
                    "headline": "本期未能完成 AI 编辑",
                    "summary": "暂时无法生成发现日报，请稍后再试。",
                    "items": self._degraded(key, materials).get("items", []),
                    "degraded": True,
                }
        return report

    # ------------------------------------------------------------------
    # 缓存
    # ------------------------------------------------------------------
    def archive(self):
        """列出可直接阅读的期刊，不触发生成，也不返回整份正文。"""
        reports = self.db.daily_reports.find(
            {"schema": 2, "editions.beta1.status": "ready", "editions.beta1.items.0": {"$exists": True}},
            {"_id": 0, "date": 1, "episode_count": 1, "editions.beta1.headline": 1},
        ).sort("date", -1)
        return [
            {"date": row["date"], "headline": row["editions"]["beta1"].get("headline", ""),
             "episode_count": row.get("episode_count", 0)}
            for row in reports
        ]

    def read(self, date_str=None):
        """只读入口：浏览历史日期不会隐式调用模型或写数据库。"""
        query = {"schema": 2, "editions.beta1": {"$exists": True}}
        if date_str:
            query["date"] = date_str
        else:
            query["editions.beta1.status"] = "ready"
            query["editions.beta1.items.0"] = {"$exists": True}
        cached = self.db.daily_reports.find_one(query, {"_id": 0}, sort=[("date", -1)])
        if not cached:
            return {"date": date_str or default_report_date(), "editions": {}, "status": "unpublished"}
        cached["editions"] = {"beta1": cached["editions"]["beta1"]}
        return cached

    def get(self, date_str=None, force=False):
        if date_str:
            target = date_str
        else:
            latest = self.db.daily_reports.find_one({"schema": 2}, {"date": 1}, sort=[("date", -1)])
            target = (latest or {}).get("date") or default_report_date()
        if not force:
            cached = self.db.daily_reports.find_one({"date": target, "schema": 2})
            if cached and "beta1" in (cached.get("editions") or {}):
                cached["editions"] = {"beta1": cached["editions"]["beta1"]}
                cached["_id"] = str(cached["_id"])
                cached["cached"] = True
                return cached
        with _publication_slot(self.db, target) as slot:
            report = self.build(target)
            return self._publish(report, slot)

    def _publish(self, report, slot):
        """Only the current lease holder can write. Never downgrade a published issue."""
        if not self.db.daily_report_runs.find_one(slot):
            raise ReportBusy
        if not _is_published_report(report) and _is_published_report(self.read(report["date"])):
            report["preserved_previous"] = True
            return report
        self.db.daily_reports.update_one(
            {"date": report["date"]},
            {"$set": {**report, "updated_at": datetime.now(timezone.utc).replace(tzinfo=None)}},
            upsert=True,
        )
        report["cached"] = False
        return report


MAX_AUTO_DAILY_ATTEMPTS = 4
AUTO_DAILY_RETRY_COOLDOWN_MINUTES = 60
BACKFILL_DAYS = 3


def _is_published_report(report):
    edition = ((report or {}).get("editions") or {}).get("beta1") or {}
    return (report or {}).get("schema", 2) == 2 and edition.get("status") == "ready" and bool(edition.get("items"))


def should_run_daily_report(now=None):
    local = _as_hk(now or datetime.now(HONG_KONG))
    return local.time() >= time(0, 5)


def _eligible(existing, state, local, limit, cooldown):
    if _is_published_report(existing):
        # A manually edited issue is final. Check an early automatic issue once
        # after the default twelve-hour feed cycle for late arrivals.
        return bool(
            state.get("fingerprint") and not state.get("rechecked")
            and state.get("published_at") == existing.get("generated_at")
            and (existing["date"] < default_report_date(local) or local.hour >= 13)
            and _attempts(existing, state) < limit
        )
    attempts = _attempts(existing, state)
    if attempts >= limit:
        return False
    retry = next_retry_at(existing, state, cooldown)
    return retry is None or local >= retry


def _attempts(existing, state):
    value = state.get("attempts")
    if value is None:
        value = existing.get("auto_attempts") or 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return MAX_AUTO_DAILY_ATTEMPTS


def next_retry_at(existing, state, cooldown=AUTO_DAILY_RETRY_COOLDOWN_MINUTES):
    """Keep two of the four calls for the morning and the afternoon feed cycles."""
    attempts = _attempts(existing, state)
    last = _as_hk(state.get("attempted_at") or (existing.get("updated_at") if attempts else None))
    if not last:
        return None
    retry = last + timedelta(minutes=cooldown)
    target = existing.get("date") or state.get("_id")
    if target and attempts in (2, 3):
        morning = datetime.fromisoformat(target).date() + timedelta(days=1)
        retry = max(retry, datetime.combine(morning, time(7 if attempts == 2 else 13), HONG_KONG))
    return retry


def _generate_day(db, day, local, limit, cooldown):
    def current():
        return db.daily_reports.find_one({"date": day}) or {}, db.daily_report_runs.find_one({"_id": day}) or {}

    existing, state = current()
    if not _eligible(existing, state, local, limit, cooldown):
        return None

    service = DailyReportService(db)
    _, materials = service.collect(day)
    if not materials:
        return None
    fingerprint = hashlib.sha256(json.dumps(sorted(
        (row["episode_id"], row["text_hash"], row["has_transcript"]) for row in materials
    )).encode()).hexdigest()

    with _publication_slot(db, day) as slot:
        existing, state = current()
        if not _eligible(existing, state, local, limit, cooldown):
            return None
        supplement = _is_published_report(existing)
        if supplement:
            if state["fingerprint"] == fingerprint or len(materials) < existing.get("episode_count", 0):
                db.daily_report_runs.update_one(slot, {"$set": {"rechecked": True}})
                return None
        attempt = _attempts(existing, state) + 1
        # Reserve the attempt before upstream calls so crashes also respect the budget.
        db.daily_report_runs.update_one(slot, {"$set": {
            "attempts": attempt, "attempted_at": local.astimezone(timezone.utc).replace(tzinfo=None),
            "rechecked": supplement or day < default_report_date(local) or local.hour >= 13,
        }})
        report = service.build(day, materials=materials)
        report["auto_attempts"] = attempt
        service._publish(report, slot)
        if _is_published_report(report):
            db.daily_report_runs.update_one(slot, {"$set": {
                "fingerprint": fingerprint, "published_at": report["generated_at"],
            }})
        return report


def generate_previous_day(db, now=None, *, retry_cooldown_minutes=AUTO_DAILY_RETRY_COOLDOWN_MINUTES,
                          max_attempts=MAX_AUTO_DAILY_ATTEMPTS, lookback_days=1):
    """At most one issue per tick, prioritizing yesterday, with bounded catch-up."""
    local = _as_hk(now or datetime.now(HONG_KONG))
    if not should_run_daily_report(local) or not _enabled(db):
        return None
    for age in range(1, min(lookback_days, BACKFILL_DAYS) + 1):
        day = (local.date() - timedelta(days=age)).isoformat()
        try:
            report = _generate_day(db, day, local, max_attempts, retry_cooldown_minutes)
        except ReportBusy:
            return None
        except (ValueError, TypeError, OverflowError) as error:
            logger.warning("日报 %s 数据格式异常 (%s)", day, type(error).__name__)
            continue
        if report is not None:
            return report
    return None


_scheduler_lock = threading.Lock()


def start_daily_report_scheduler(app):
    """One background thread per app. Restarts are covered by the persisted lease."""
    def run():
        import time as timer
        from .daily_digest import run_daily_cycle

        timer.sleep(30)
        while True:
            try:
                with app.app_context():
                    report = run_daily_cycle(app.db)
                    if report:
                        logger.info("日报 %s %s，自动尝试 %d", report["date"],
                                    report["editions"]["beta1"]["status"], report["auto_attempts"])
            except Exception as error:
                logger.warning("日报自动生成失败 (%s)", type(error).__name__)
            timer.sleep(300)

    with _scheduler_lock:
        worker = app.extensions.get("daily-report-scheduler")
        if not worker or not worker.is_alive():
            worker = threading.Thread(target=run, name="daily-report-scheduler", daemon=True)
            app.extensions["daily-report-scheduler"] = worker
            worker.start()
        return worker
