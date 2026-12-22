# -*- coding: utf-8 -*-
"""日报：三个独立、严肃的编辑任务（不是同一份数据的三种排版）。

共同目标：用中文回顾「前一天发现了什么」。默认生成日期 = 昨天（香港时间）。
三个版本是三条独立流水线，各有自己的取材标准、提示词、结构化输出与引用：

- 日报beta1（发现日报）：昨天值得记住的新事实/数据/产品/研究结论；

流水线：逐集资料卡片（findings/opinions/signals，带原文引述）→ 每版独立综合。
结果按日期缓存到 `daily_reports`；中途产物缓存在 `daily_notes`。
"""
import hashlib
import json
import logging
import re
from difflib import SequenceMatcher
from datetime import datetime, time, timedelta, timezone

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
    text = re.sub(r"<[^>]+>", " ", value or "")
    text = re.sub(r"\s+", " ", text).strip()
    if limit and len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def _as_hk(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc).astimezone(HONG_KONG) if value.tzinfo is None else value.astimezone(HONG_KONG)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc).astimezone(HONG_KONG) if parsed.tzinfo is None else parsed.astimezone(HONG_KONG)
    except Exception:
        return None


def default_report_date(now=None):
    """日报默认看"前一天"（香港时间）。"""
    now = now or datetime.now(HONG_KONG)
    return (now.date() - timedelta(days=1)).isoformat()


class DailyReportService:
    def __init__(self, db):
        self.db = db

    # ------------------------------------------------------------------
    # 取材
    # ------------------------------------------------------------------
    def _feed_titles(self):
        return {feed["_id"]: feed.get("title", "") for feed in self.db.feeds.find({}, {"title": 1})}

    def _episode_material(self, episode, feed_titles):
        transcript = self.db.transcripts.find_one(
            {"episode_id": episode["_id"]}, {"text": 1, "segments": 1, "updated_at": 1}
        )
        text = _plain((transcript or {}).get("text") or "")
        summary = _plain(episode.get("summary") or episode.get("content") or "")
        quality = None
        if text:
            from .transcript_quality_service import analyze_transcript

            quality = analyze_transcript(text, episode.get("title", ""))
            if quality["status"] == "bad":
                text = ""  # 坏稿不进日报，退回简介
        if not text and not summary:
            return None
        local = _as_hk(episode.get("published"))
        body = text[:MAX_MATERIAL_CHARS] if text else summary[:MAX_MATERIAL_CHARS]
        return {
            "episode_id": str(episode["_id"]),
            "title": episode.get("title", ""),
            "feed": feed_titles.get(episode.get("feed_id"), ""),
            "published": local.isoformat() if local else "",
            "time": local.strftime("%H:%M") if local else "",
            "duration": int(episode.get("duration") or 0),
            "summary": summary[:1200],
            "body": body,
            "has_transcript": bool(text),
            "quality": quality,
            "text_hash": hashlib.sha256((text or summary).encode("utf-8")).hexdigest(),
        }

    def collect(self, date_str=None, max_episodes=MAX_EPISODES):
        target = date_str or default_report_date()
        feeds = self._feed_titles()
        day_start = datetime.combine(datetime.fromisoformat(target).date(), time.min, tzinfo=HONG_KONG)
        day_end = day_start + timedelta(days=1)
        materials = []
        for episode in self.db.episodes.find({"feed_id": {"$in": list(feeds)}}):
            local = _as_hk(episode.get("published"))
            if local is None or not (day_start <= local < day_end):
                continue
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
        if cached:
            return cached.get("notes") or {}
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
            logger.warning("日报资料卡片失败 %s: %s", material["title"][:30], error)
            notes = {}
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
        lookup = {str(item.get("index")): (item.get("evidence") or "") for item in (result.get("evidences") or [])}
        for index, item in enumerate(data.get("items") or []):
            candidate = lookup.get(str(index))
            episode_id = str(item.get("episode_id") or "")
            if candidate and evidence_ok(candidate, episode_id):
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

    def build(self, date_str=None):
        target, materials = self.collect(date_str)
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
        for material in materials:
            notes = self._episode_notes(material)
            if notes:
                notes_by_episode[material["episode_id"]] = notes

        recent_signatures = self._recent_signatures()
        for key, meta in EDITIONS.items():
            try:
                data = self._quality_filter(key, self._synthesize(key, materials, notes_by_episode), recent_signatures)
                report["editions"][key] = {
                    "key": key, **meta, "status": "ready" if data.get("items") else "empty",
                    "headline": data.get("headline", ""),
                    "summary": data.get("summary", ""),
                    "items": data.get("items", []),
                    "quality": data.get("quality"),
                }
            except Exception as error:
                logger.exception("日报 %s 生成失败: %s", key, error)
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
        report = self.build(target)
        # An upstream failure should never replace a readable edition.
        if report["editions"]["beta1"]["status"] != "ready":
            previous = self.read(target)
            if (previous.get("editions") or {}).get("beta1", {}).get("status") == "ready":
                report["preserved_previous"] = True
                return report
        self.db.daily_reports.update_one(
            {"date": report["date"]},
            {"$set": {**report, "updated_at": datetime.utcnow()}},
            upsert=True,
        )
        report["cached"] = False
        return report


MAX_AUTO_DAILY_ATTEMPTS = 4
AUTO_DAILY_RETRY_COOLDOWN_MINUTES = 60


def _is_published_report(report):
    edition = ((report or {}).get("editions") or {}).get("beta1") or {}
    return edition.get("status") == "ready" and bool(edition.get("items"))


def should_run_daily_report(now=None):
    """香港时间 00:05 之后全天允许补生成昨天日报（已发布即幂等跳过）。"""
    local = (now or datetime.now(HONG_KONG)).astimezone(HONG_KONG)
    return not (local.hour == 0 and local.minute < 5)


def generate_previous_day(
    db,
    now=None,
    *,
    retry_cooldown_minutes=AUTO_DAILY_RETRY_COOLDOWN_MINUTES,
    max_attempts=MAX_AUTO_DAILY_ATTEMPTS,
):
    """00:05 之后补生成"昨天"的日报；已发布则跳过，无材料不落空档，失败按冷却重试。"""
    now = now or datetime.now(HONG_KONG)
    local_now = now.astimezone(HONG_KONG)
    utc_now = local_now.astimezone(timezone.utc).replace(tzinfo=None)
    yesterday = (local_now.date() - timedelta(days=1)).isoformat()

    existing = db.daily_reports.find_one({"date": yesterday})
    if _is_published_report(existing):
        return None

    if existing:
        edition = (existing.get("editions") or {}).get("beta1") or {}
        if edition.get("status") == "degraded":
            attempts = int(existing.get("auto_attempts") or 1)
            if attempts >= max_attempts:
                return None
            updated_at = existing.get("updated_at")
            if isinstance(updated_at, datetime):
                updated_utc = (
                    updated_at.astimezone(timezone.utc).replace(tzinfo=None)
                    if updated_at.tzinfo is not None
                    else updated_at
                )
                if utc_now - updated_utc < timedelta(minutes=retry_cooldown_minutes):
                    return None

    service = DailyReportService(db)
    _, materials = service.collect(yesterday)
    if not materials:
        return None

    report = service.get(yesterday, force=True)
    if not _is_published_report(report):
        prev_attempts = int((existing or {}).get("auto_attempts") or 0)
        db.daily_reports.update_one(
            {"date": yesterday},
            {"$set": {"auto_attempts": prev_attempts + 1, "updated_at": utc_now}},
        )
        report["auto_attempts"] = prev_attempts + 1
    return report


def start_daily_report_scheduler(app):
    """每天香港时间 00:05 之后自动补生成"昨天"的日报（幂等，已发布则跳过）。"""
    import threading
    import time as _time

    def run():
        while True:
            try:
                now = datetime.now(HONG_KONG)
                if should_run_daily_report(now):
                    with app.app_context():
                        generate_previous_day(app.db, now)
            except Exception:
                logger.exception("日报自动生成失败")
            _time.sleep(300)

    threading.Thread(target=run, name="daily-report-scheduler", daemon=True).start()
