"""自动刷新视频源、失败重试与字幕补齐的业务回归测试。"""
from datetime import datetime, timedelta

from bson import ObjectId

from app.models.episode import Episode
from app.models.feed import Feed
from app.services.auto_refresher import FeedAutoRefresher
from app.services.bilibili_service import BilibiliService
from app.services.youtube_service import YouTubeService
from tests.conftest import MockCollection, MockDB
from tests.test_feed_refresh_queue import ImmediateQueue


NOW = datetime(2026, 10, 1, 12)


class FrozenDatetime(datetime):
    @classmethod
    def utcnow(cls):
        return NOW


class FeedCollection(MockCollection):
    """补充共享轻量 mock 尚未支持的 MongoDB $or。"""
    def _match(self, doc, query):
        conditions = query.get("$or")
        remaining = {key: value for key, value in query.items() if key != "$or"}
        return super()._match(doc, remaining) and (
            conditions is None or any(super(FeedCollection, self)._match(doc, item) for item in conditions)
        )


def make_db(monkeypatch):
    monkeypatch.setattr("app.services.auto_refresher.datetime", FrozenDatetime)
    monkeypatch.setattr("app.services.feed_sync_service.datetime", FrozenDatetime)
    db = MockDB()
    db.feeds = FeedCollection("feeds")
    return db


def add_feed(db, feed_type=Feed.TYPE_RSS, status=Feed.STATUS_ACTIVE, hours_ago=13):
    feed = Feed.create(
        "https://example.com/feed", title="Channel", type=feed_type,
        channel_ref="channel-1", owner_id="user-1",
    )
    feed.update({"_id": ObjectId(), "status": status, "last_checked": NOW - timedelta(hours=hours_ago)})
    db.feeds._data.append(feed)
    return feed


def reject_rss(monkeypatch):
    def parse_feed(*args, **kwargs):
        raise AssertionError("视频频道不应调用 RSS 解析器")
    monkeypatch.setattr("app.services.rss_service.RSSService.parse_feed", parse_feed)
    monkeypatch.setattr("time.sleep", lambda seconds: None)


def test_refresh_selection_retries_errors_but_respects_interval_and_paused(monkeypatch):
    from tests.test_feed_refresh_queue import many_per_tick

    db = make_db(monkeypatch)
    active_old = add_feed(db)
    error_old = add_feed(db, status=Feed.STATUS_ERROR)
    active_none = add_feed(db)
    active_none["last_checked"] = None
    error_missing = add_feed(db, status=Feed.STATUS_ERROR)
    error_missing.pop("last_checked")
    add_feed(db, status=Feed.STATUS_PAUSED)
    add_feed(db, hours_ago=1)
    add_feed(db, status=Feed.STATUS_ERROR, hours_ago=1)
    add_feed(db, status=Feed.STATUS_ERROR, hours_ago=11)
    selected = []
    refresher = FeedAutoRefresher(db, queue=ImmediateQueue())
    monkeypatch.setattr(refresher, "_refresh_single_feed", lambda feed: selected.append(feed["_id"]))

    refresher._check_and_refresh_feeds(many_per_tick(feeds_per_tick=20))

    # 12 小时统一间隔：11 小时前检查过的源（含失败源）这一轮不动
    assert set(selected) == {active_old["_id"], error_old["_id"], active_none["_id"], error_missing["_id"]}


def test_auto_youtube_refresh_discovers_video_and_queues_transcripts(monkeypatch):
    """刷新只负责列表同步；字幕进全局队列，新剧集插到历史积压之前。"""
    from app.services import transcript_queue_service

    db = make_db(monkeypatch)
    reject_rss(monkeypatch)
    feed = add_feed(db, Feed.TYPE_YOUTUBE, Feed.STATUS_ERROR)
    feed["check_error"] = "RSS parse error"
    previous = Episode.create(feed["_id"], "youtube:old", "Old", owner_id="user-1")
    db.episodes.insert_one(previous)
    videos = [{"video_id": vid, "title": vid, "published": NOW} for vid in ("old", "new")]
    monkeypatch.setattr(YouTubeService, "fetch_channel_videos", classmethod(lambda cls, channel: (videos, None)))
    monkeypatch.setattr(YouTubeService, "fetch_metadata", classmethod(lambda cls, vid: (
        {"title": vid, "duration": 120, "uploader": "Channel", "thumbnail": ""}, None)))

    queue = transcript_queue_service.TranscriptQueue(db=db)
    monkeypatch.setattr(transcript_queue_service, "_queue_instance", queue)

    FeedAutoRefresher(db, queue=ImmediateQueue())._check_and_refresh_feeds(
        __import__("tests.test_feed_refresh_queue", fromlist=["many_per_tick"]).many_per_tick())

    stored = db.feeds.find_one({"_id": feed["_id"]})
    assert stored["status"] == Feed.STATUS_ACTIVE
    assert stored["check_error"] is None
    assert stored["episode_count"] == 2
    assert db.episodes.count_documents({"feed_id": feed["_id"]}) == 2
    pending = queue.snapshot()["pending"]
    assert {item["title"] for item in pending} == {"old", "new"}
    # 新发现的一期排在最前（priority 0），历史积压在后
    assert pending[0]["title"] == "new"
    assert pending[0]["priority"] == 0


def test_manual_bilibili_refresh_backfills_without_refetching_existing_transcript(monkeypatch):
    db = make_db(monkeypatch)
    reject_rss(monkeypatch)
    feed = add_feed(db, Feed.TYPE_BILIBILI)
    for bvid in ("old", "done"):
        episode = Episode.create(feed["_id"], f"bilibili:{bvid}", bvid, owner_id="user-1")
        db.episodes.insert_one(episode)
        if bvid == "done":
            db.transcripts.insert_one({"episode_id": episode["_id"], "owner_id": "user-1", "text": "Existing done subtitle"})
    videos = [{"bvid": bvid, "title": bvid, "duration": 60, "cover": ""} for bvid in ("old", "new", "done")]
    monkeypatch.setattr(BilibiliService, "fetch_uploader_videos", classmethod(lambda cls, channel: (videos, None)))
    subtitle_calls = []
    def fetch_subtitle(cls, bvid, title=""):
        subtitle_calls.append(bvid)
        return {"text": f"Full subtitle for {bvid}", "segments": [], "language": "zh"}, None
    monkeypatch.setattr(BilibiliService, "fetch_ai_subtitle", classmethod(fetch_subtitle))

    from app.services.feed_sync_service import FeedSyncService
    FeedSyncService(db, queue=ImmediateQueue()).refresh(str(feed["_id"]))

    assert subtitle_calls == ["old", "new"]
    assert db.episodes.count_documents({"feed_id": feed["_id"]}) == 3
    assert db.transcripts.count_documents({"owner_id": "user-1"}) == 3
    assert db.feeds.find_one({"_id": feed["_id"]})["episode_count"] == 3
    for bvid in ("old", "new"):
        episode = db.episodes.find_one({"guid": f"bilibili:{bvid}"})
        assert db.transcripts.find_one({"episode_id": episode["_id"]})["source"] == "bilibili"


def test_failed_refresh_records_attempt_and_continues_with_other_feeds(monkeypatch):
    db = make_db(monkeypatch)
    video = add_feed(db, Feed.TYPE_YOUTUBE, Feed.STATUS_ERROR)
    rss = add_feed(db)
    calls = []
    def fetch_videos(cls, channel):
        calls.append(channel)
        return None, "upstream unavailable"
    monkeypatch.setattr(YouTubeService, "fetch_channel_videos", classmethod(fetch_videos))
    monkeypatch.setattr("app.services.rss_service.RSSService.parse_feed", lambda url: ({"episodes": []}, None))
    refresher = FeedAutoRefresher(db, queue=ImmediateQueue())
    from tests.test_feed_refresh_queue import many_per_tick

    refresher._check_and_refresh_feeds(many_per_tick(feeds_per_tick=20))
    refresher._check_and_refresh_feeds(many_per_tick(feeds_per_tick=20))

    stored = db.feeds.find_one({"_id": video["_id"]})
    assert stored["status"] == Feed.STATUS_ERROR
    assert stored["check_error"] == "upstream unavailable"
    assert stored["last_checked"] == NOW
    # 失败源按同一间隔重试：同一天内失败后不再立刻重打
    assert calls == ["channel-1"]
    assert db.feeds.find_one({"_id": rss["_id"]})["last_checked"] == NOW


def test_overdue_queues_oldest_first_including_exact_boundary(monkeypatch):
    from app.services.refresh_settings import defaults

    db = make_db(monkeypatch)
    due = add_feed(db, hours_ago=12)
    old = add_feed(db, hours_ago=48)
    newer = add_feed(db, hours_ago=15)
    waiting = add_feed(db)
    waiting["last_checked"] = None
    assert [item["_id"] for item in FeedAutoRefresher(db)._due_feeds(defaults())] == [
        row["_id"] for row in (waiting, old, newer, due)
    ]


def test_temporary_settings_error_does_not_end_refresh_loop(monkeypatch):
    from unittest.mock import Mock
    from app.services.refresh_settings import defaults

    db = make_db(monkeypatch)
    refresher = FeedAutoRefresher(db)
    refresher._running = True
    monkeypatch.setattr(refresher, "_settings", Mock(side_effect=[RuntimeError("offline"), defaults()]))
    waits = []
    monkeypatch.setattr("app.services.auto_refresher.time.sleep", waits.append)
    monkeypatch.setattr(refresher, "_check_and_refresh_feeds", lambda settings: setattr(refresher, "_running", False))
    monkeypatch.setattr(refresher, "_maybe_sweep_transcripts", lambda settings: None)
    monkeypatch.setattr(refresher, "_maybe_purge_trash", lambda: None)
    refresher._run_loop()
    assert waits == [30, 60, 15 * 60]
