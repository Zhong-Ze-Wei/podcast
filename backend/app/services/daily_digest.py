"""A source-based rolling brief, independent of the overnight AI editor."""
import html
import logging
import re
from datetime import datetime, time, timedelta, timezone
from heapq import nlargest
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from .daily_report_service import (
    BACKFILL_DAYS, HONG_KONG, MAX_AUTO_DAILY_ATTEMPTS, DailyReportService, _as_hk,
    _attempts, _description, _enabled, _is_published_report, _plain, _seconds,
    default_report_date, generate_previous_day, next_retry_at,
)
from .refresh_settings import get_settings
from .transcript_quality_service import analyze_transcript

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
                  "summary": 1, "content": 1, "description": 1}
        recent, older = [], []
        for episode in self.db.episodes.find(query, fields).sort([("created_at", -1), ("_id", -1)]):
            published = _as_hk(episode.get("published"))
            if published and published < start:
                if published >= start - timedelta(days=BACKFILL_DAYS):
                    recent.append((published, episode))
                elif len(older) < 12:
                    older.append((published, episode))
                if len(recent) == 12:
                    break
        return self._describe((recent + older)[:12], feeds)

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
        descriptions = {ep["_id"]: _description(ep) for _, ep in episodes}
        missing = [key for key in ids if not descriptions[key]]
        transcripts = {}
        if missing:
            for doc in self.db.transcripts.find(
                {"episode_id": {"$in": missing}}, {"text": 1, "episode_id": 1}
            ):
                text = doc.get("text")
                if isinstance(text, str) and text:
                    transcripts[doc["episode_id"]] = _plain(text[:3000])
        items = []
        for local, ep in episodes:
            key = ep["_id"]
            title = _plain(ep.get("title"), 300)
            transcript = transcripts.get(key)
            if transcript and analyze_transcript(transcript, title)["status"] == "bad":
                transcript = ""
            source = _excerpt(descriptions[key] or transcript)
            excerpt = summaries.get(key) or source
            kind = ("summary" if summaries.get(key) else "description" if descriptions[key]
                    else "transcript" if excerpt else "title")
            items.append({
                "episode_id": str(ep["_id"]), "feed_id": str(ep["feed_id"]),
                "feed": _plain(feeds[ep["feed_id"]], 120), "title": title,
                "time": local.strftime("%H:%M"), "published": local.isoformat(),
                "duration": _seconds(ep.get("duration")),
                "kind": kind, "excerpt": excerpt, "has_source": bool(source),
            })
        return items

    def live(self, now=None):
        """Reads only. Opening the app never refreshes a feed, persists a report or calls a model."""
        local = _clock(now)
        result = self._cards(local.date().isoformat(), through=local)
        yesterday = default_report_date(local)
        report = self.editor.read(yesterday)
        archived = self._snapshot(yesterday, local)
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
                "archived": bool(archived and archived["episode_count"]) or _is_published_report(report),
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
        if not _enabled(self.db):
            return {"state": "paused"}
        if day == default_report_date(local) and local.time() < time(0, 5):
            return {"state": "scheduled"}
        if digest and not digest["items"]:
            return {"state": "no_episodes"}
        if digest and all(not item.get("has_source") for item in digest["items"]):
            return {"state": "no_text"}
        if _attempts(report, run) >= MAX_AUTO_DAILY_ATTEMPTS:
            return {"state": "exhausted"}
        retry = next_retry_at(report, run)
        if retry and retry > local:
            return {"state": "retry", "retry_at": retry.isoformat(timespec="minutes")}
        return {"state": "waiting"}

    def _snapshot(self, day, local):
        saved = self.db.daily_digests.find_one({"_id": day}, {"_id": 0, "revision": 0})
        # Readers can cross midnight before the first worker tick. Never write on GET.
        if not saved and (local.date() - timedelta(days=BACKFILL_DAYS)).isoformat() <= day < local.date().isoformat():
            return self._cards(day)
        return saved

    def _save_snapshot(self, day, local):
        previous = self.db.daily_digests.find_one({"_id": day})
        data = self._cards(day)
        if previous and all(previous.get(key) == value for key, value in data.items()):
            return
        data.update(saved_at=local.isoformat(), revision=uuid4().hex)
        if not previous:
            try:
                self.db.daily_digests.insert_one({"_id": day, **data})
            except DuplicateKeyError:
                pass  # Another worker committed first. Never overwrite its result.
            return
        self.db.daily_digests.update_one(
            {"_id": day, "revision": previous.get("revision")}, {"$set": data}
        )

    def archive_recent(self, now=None):
        """Snapshots have their own date key. They can never mask or replace an edited issue."""
        local = _clock(now)
        for age in range(1, BACKFILL_DAYS + 1):
            day = (local.date() - timedelta(days=age)).isoformat()
            try:
                self._save_snapshot(day, local)
            except (ValueError, TypeError, OverflowError) as error:
                logger.warning("节目简报 %s 数据异常 (%s)", day, type(error).__name__)

    def archive(self, now=None):
        entries = {item["date"]: item for item in self.editor.archive()}
        for doc in self.db.daily_digests.find({"episode_count": {"$gt": 0}}, {"date": 1, "episode_count": 1}):
            entries.setdefault(doc["date"], {"date": doc["date"], "digest_only": True,
                                             "episode_count": doc["episode_count"]})
        # The date picker and the default reader must agree before the first tick.
        local = _clock(now)
        yesterday = default_report_date(local)
        if yesterday not in entries:
            issue = self._snapshot(yesterday, local)
            if issue and issue["episode_count"]:
                entries[yesterday] = {"date": yesterday, "digest_only": True,
                                      "episode_count": issue["episode_count"]}
        return sorted(entries.values(), key=lambda row: row["date"], reverse=True)

    def read(self, day=None, now=None):
        local = _clock(now)
        if not day:
            latest = self.db.daily_digests.find_one({"episode_count": {"$gt": 0}}, {"date": 1}, sort=[("_id", -1)])
            edited = self.editor.read()
            yesterday = default_report_date(local)
            latest_day = max(latest["date"] if latest else "", edited["date"] if _is_published_report(edited) else "")
            if latest_day < yesterday and self._snapshot(yesterday, local)["episode_count"]:
                latest_day = yesterday
            day = latest_day or yesterday
        report = self.editor.read(day)
        digest = self._snapshot(day, local)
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
