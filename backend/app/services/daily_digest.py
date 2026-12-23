"""A source-based rolling brief, independent of the overnight AI editor."""
import html
import logging
import re
from datetime import datetime, time, timedelta, timezone
from heapq import nlargest

from flask import has_app_context
from pymongo.errors import DuplicateKeyError

from .ai_control import is_ai_analysis_enabled
from .daily_report_service import (
    BACKFILL_DAYS, HONG_KONG, MAX_AUTO_DAILY_ATTEMPTS, DailyReportService, _as_hk,
    _is_published_report, _plain, default_report_date, generate_previous_day, next_retry_at,
)
from .refresh_settings import get_settings

logger = logging.getLogger(__name__)
# Keep both the UI payload and the per-day document bounded even during bulk imports.
MAX_CARDS = 120


def _excerpt(value):
    if not isinstance(value, str):
        return ""
    text = html.unescape(value[:12000])
    text = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", text, flags=re.I | re.S)
    text = _plain(re.sub(r"https?://[^\s<>]+", " ", text))
    if len(text) <= 180:
        return text
    # Prefer complete sentences. A fragment is visibly an excerpt, never an AI quote.
    sentences = list(re.finditer(r"[。！？!?]|\.(?=\s)", text[:180]))
    if sentences and sentences[-1].end() >= 60:
        return text[:sentences[-1].end()]
    return text[:177].rstrip() + "…"


def _summary(doc):
    for key in ("tldr", "content"):
        value = doc.get(key)
        if isinstance(value, dict):
            value = value.get("tldr")
        excerpt = _excerpt(value)
        if excerpt:
            return excerpt
    return ""


def _clock(now):
    return _as_hk(now or datetime.now(HONG_KONG))


class DailyDigest:
    def __init__(self, db):
        self.db = db
        self.editor = DailyReportService(db)

    def _cards(self, day, through=None):
        feeds = self.editor._feed_titles()
        count = 0
        sources = set()

        def candidates():
            nonlocal count
            for local, ep in self.editor.day_episodes(day, feeds, through=through):
                count += 1
                sources.add(ep["feed_id"])
                yield local, ep

        episodes = nlargest(MAX_CARDS, candidates(), key=lambda pair: (pair[0], str(pair[1]["_id"])))
        return {"date": day, "items": self._describe(episodes, feeds),
                "episode_count": count, "feed_count": len(sources)}

    def _arrivals(self, local):
        """Show late feed syncs without changing the issue to which an episode belongs."""
        feeds = self.editor._feed_titles()
        start = datetime.combine(local.date(), time.min, HONG_KONG)
        query = {"feed_id": {"$in": list(feeds)}, "created_at": {
            "$gte": start.astimezone(timezone.utc).replace(tzinfo=None),
            "$lte": local.astimezone(timezone.utc).replace(tzinfo=None),
        }}
        fields = {"feed_id": 1, "title": 1, "published": 1, "created_at": 1, "duration": 1,
                  "summary": 1, "content": 1}
        late = []
        for episode in self.db.episodes.find(query, fields).sort([("created_at", -1), ("_id", -1)]):
            published = _as_hk(episode.get("published"))
            if published and published < start:
                late.append((published, episode))
                if len(late) == 12:
                    break
        return self._describe(late, feeds)

    def _describe(self, episodes, feeds):
        ids = [ep["_id"] for _, ep in episodes]
        summaries = {}
        if ids:
            for doc in self.db.summaries.find(
                {"episode_id": {"$in": ids}}, {"episode_id": 1, "tldr": 1, "content.tldr": 1}
            ).sort("_id", -1):
                excerpt = _summary(doc)
                if excerpt:
                    summaries.setdefault(doc["episode_id"], excerpt)
        items = []
        for local, ep in episodes:
            excerpt = summaries.get(ep["_id"])
            kind = "summary"
            if not excerpt:
                excerpt = _excerpt(ep.get("summary")) or _excerpt(ep.get("content"))
                kind = "description"
            if not excerpt:
                # Apply the same transcript-quality gate as the editor.
                material = self.editor._episode_material(ep, feeds)
                excerpt = _excerpt(material["body"]) if material and material["has_transcript"] else ""
                kind = "transcript" if excerpt else "title"
            duration = ep.get("duration")
            items.append({
                "episode_id": str(ep["_id"]), "feed_id": str(ep["feed_id"]),
                "feed": _plain(feeds[ep["feed_id"]], 120), "title": _plain(ep.get("title"), 300),
                "time": local.strftime("%H:%M"), "published": local.isoformat(),
                "duration": int(duration) if isinstance(duration, (int, float)) and 0 < duration < 1e8 else 0,
                "kind": kind, "excerpt": excerpt,
            })
        return items

    def live(self, now=None):
        """Reads only. Opening the app never refreshes a feed, persists a report or calls a model."""
        local = _clock(now)
        result = self._cards(local.date().isoformat(), through=local)
        yesterday = default_report_date(local)
        report = self.editor.read(yesterday)
        archived = self.db.daily_digests.find_one({"_id": yesterday})
        refresh = get_settings(self.db)
        result.update(
            as_of=local.isoformat(timespec="seconds"),
            arrivals=self._arrivals(local),
            refresh_enabled=refresh["enabled"],
            interval_hours=refresh["feed_interval_hours"],
            previous={
                "date": yesterday,
                "headline": (report["editions"].get("beta1") or {}).get("headline", "")
                if _is_published_report(report) else "",
                "archived": bool(archived) or _is_published_report(report),
                **self._delivery(report, archived, local),
            },
        )
        return result

    def _delivery(self, report, digest, local):
        day = report["date"]
        if _is_published_report(report):
            return {"state": "ready"}
        if day >= local.date().isoformat():
            return {"state": "open"}
        if day < (local.date() - timedelta(days=BACKFILL_DAYS)).isoformat():
            return {"state": "closed"}
        run = self.db.daily_report_runs.find_one({"_id": day}) or {}
        lease = _as_hk(run.get("lease_until"))
        if lease and lease > local:
            return {"state": "generating"}
        if has_app_context() and not is_ai_analysis_enabled():
            return {"state": "paused"}
        if day == default_report_date(local) and local.time() < time(0, 5):
            return {"state": "scheduled"}
        if digest and not digest["items"]:
            return {"state": "no_episodes"}
        if digest and all(item["kind"] == "title" for item in digest["items"]):
            return {"state": "no_text"}
        if run.get("attempts", report.get("auto_attempts", 0)) >= MAX_AUTO_DAILY_ATTEMPTS:
            return {"state": "exhausted"}
        retry = next_retry_at(report, run)
        if retry and retry > local:
            return {"state": "retry", "retry_at": retry.isoformat(timespec="minutes")}
        return {"state": "waiting"}

    def archive_recent(self, now=None):
        """Snapshots have their own date key. They can never mask or replace an edited issue."""
        local = _clock(now)
        for age in range(1, BACKFILL_DAYS + 1):
            day = (local.date() - timedelta(days=age)).isoformat()
            previous = self.db.daily_digests.find_one({"_id": day})
            data = self._cards(day)
            if previous and all(previous.get(key) == value for key, value in data.items()):
                continue
            guard = {"_id": day}
            if previous:
                guard["saved_at"] = previous["saved_at"]
            try:
                self.db.daily_digests.update_one(
                    guard, {"$set": {**data, "saved_at": local.isoformat()}}, upsert=not previous
                )
            except DuplicateKeyError:
                # A second process won the first insert. Recheck on the next scheduled pass.
                continue

    def archive(self):
        entries = {item["date"]: item for item in self.editor.archive()}
        for doc in self.db.daily_digests.find({}, {"date": 1, "episode_count": 1}):
            entries.setdefault(doc["date"], {"date": doc["date"], "digest_only": True,
                                             "episode_count": doc["episode_count"]})
        return sorted(entries.values(), key=lambda row: row["date"], reverse=True)

    def read(self, day=None, now=None):
        local = _clock(now)
        if not day:
            latest = self.db.daily_digests.find_one({}, {"date": 1}, sort=[("_id", -1)])
            edited = self.editor.read()
            day = max(filter(None, [
                latest and latest["date"], edited["date"] if _is_published_report(edited) else None
            ]), default=default_report_date(local))
        report = self.editor.read(day)
        digest = self.db.daily_digests.find_one({"_id": day}, {"_id": 0})
        report["delivery"] = self._delivery(report, digest, local)
        if digest:
            report["digest"] = digest
        return report


def run_daily_cycle(db, now=None):
    local = _clock(now)
    try:
        DailyDigest(db).archive_recent(local)
    except Exception as error:
        logger.warning("节目简报归档失败 (%s)", type(error).__name__)
    return generate_previous_day(db, local, lookback_days=BACKFILL_DAYS)
