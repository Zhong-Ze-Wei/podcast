# -*- coding: utf-8 -*-
"""字幕假阴性三重防护：多客户端交叉探测 / 判死前复核 / none 结论 7 天复活。"""
from datetime import datetime, timedelta

from bson import ObjectId

from app.services.transcript_queue_service import TranscriptQueue
from tests.conftest import MockDB


def _info(tracks):
    """伪造 yt-dlp extract_info 的返回 dict：tracks 里放 "manual"/"automatic"。"""
    return {
        "title": "T",
        "subtitles": {"en": []} if "manual" in tracks else {},
        "automatic_captions": {"en": []} if "automatic" in tracks else {},
    }


class TestProbeCrossCheck:
    def _patch_ydl(self, monkeypatch, infos_per_client):
        """按调用次序返回不同的假 info：模拟第一组客户端被剥离、第二组可见。"""
        calls = {"n": 0}

        class FakeYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                index = min(calls["n"], len(infos_per_client) - 1)
                calls["n"] += 1
                return infos_per_client[index]

        monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYDL)

    def test_second_client_seeing_tracks_beats_false_negative(self, monkeypatch):
        from app.services.youtube_service import YouTubeService

        # 第一组（android/ios/web）空轨道，第二组（mweb/tv）看到 manual 轨
        self._patch_ydl(monkeypatch, [_info([]), _info(["manual"])])
        tracks, error = YouTubeService.probe_captions("abc123")
        assert error is None
        assert tracks["available"] is True

    def test_both_clients_empty_concludes_none(self, monkeypatch):
        from app.services.youtube_service import YouTubeService

        self._patch_ydl(monkeypatch, [_info([]), _info([])])
        tracks, error = YouTubeService.probe_captions("abc123")
        assert error is None
        assert tracks["available"] is False

    def test_all_failures_return_error_not_none_conclusion(self, monkeypatch):
        from app.services.youtube_service import YouTubeService

        class FailingYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=False):
                raise RuntimeError("connection reset")

        monkeypatch.setattr("yt_dlp.YoutubeDL", FailingYDL)
        tracks, error = YouTubeService.probe_captions("abc123")
        assert tracks is None
        assert error


class TestNoCaptionDeathCrossCheck:
    def _episode(self, db):
        episode_id = ObjectId()
        db.episodes._data.append({
            "_id": episode_id, "title": "E", "guid": "youtube:vid1",
            "has_transcript": False, "status": "new",
        })
        return episode_id

    def test_android_seeing_tracks_prevents_death_and_requeues(self, monkeypatch):
        db = MockDB()
        queue = TranscriptQueue(db=db)
        episode_id = self._episode(db)
        item = {"episode_id": str(episode_id), "guid": "youtube:vid1", "title": "E"}

        # 复核探测：看到轨道（available=True）。_fetch_one 是函数内 import，
        # 要 patch 源模块的类属性
        monkeypatch.setattr(
            "app.services.youtube_service.YouTubeService.probe_captions",
            classmethod(lambda cls, vid, proxy=None: ({"available": True}, None)),
        )

        class _LockStub:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        queue._lock = _LockStub()
        queue._items = []
        queue._sort_locked = lambda: None
        queue._wake = type("W", (), {"notify_all": staticmethod(lambda: None)})()
        queue._stats = {"failed": 0, "completed": 0, "throttled": 0}

        queue._fetch_one.__self__  # noqa: B018 - 只是确认绑定方法存在
        # 直接调用失败分支逻辑：模拟 fetch 返回 "No subtitles"
        from unittest.mock import patch

        with patch("app.services.youtube_service.YouTubeService.fetch_transcript",
                   return_value=(None, "No subtitles available")):
            queue._fetch_one(item)

        episode = db.episodes.find_one({"_id": episode_id})
        assert episode.get("caption_tracks_state") != "none", "看到轨道时不应判死"
        assert queue._items, "应排回队列重试"

    def test_confirmed_none_still_marks_death(self, monkeypatch):
        db = MockDB()
        queue = TranscriptQueue(db=db)
        episode_id = self._episode(db)
        item = {"episode_id": str(episode_id), "guid": "youtube:vid1", "title": "E"}

        monkeypatch.setattr(
            "app.services.youtube_service.YouTubeService.probe_captions",
            classmethod(lambda cls, vid, proxy=None: ({"available": False}, None)),
        )
        queue._lock = type("L", (), {"__enter__": lambda s: s, "__exit__": lambda s, *a: False})()
        queue._items = []
        queue._sort_locked = lambda: None
        queue._wake = type("W", (), {"notify_all": staticmethod(lambda: None)})()
        queue._stats = {"failed": 0, "completed": 0, "throttled": 0}

        from unittest.mock import patch

        with patch("app.services.youtube_service.YouTubeService.fetch_transcript",
                   return_value=(None, "No subtitles available")):
            queue._fetch_one(item)

        episode = db.episodes.find_one({"_id": episode_id})
        assert episode.get("caption_tracks_state") == "none"


class TestSweepRevivesStaleNone:
    def test_stale_none_is_reset_to_unprobed(self):
        from app.services.auto_refresher import FeedAutoRefresher

        db = MockDB()
        old_probe = datetime.utcnow() - timedelta(days=8)
        fresh_probe = datetime.utcnow() - timedelta(days=1)
        # 过期 none（应复活）与新鲜 none（不应动）
        for probe_at in (old_probe, fresh_probe):
            db.episodes._data.append({
                "_id": ObjectId(), "title": "E", "guid": "youtube:v",
                "audio_type": "video/youtube", "has_transcript": False,
                "caption_tracks_state": "none",
                "caption_probed_at": probe_at,
            })

        refresher = FeedAutoRefresher(db)
        refresher._maybe_sweep_transcripts(
            interval_minutes=0, limit=10,
        )
        states = sorted(
            (doc.get("caption_tracks_state") for doc in db.episodes._data),
            key=lambda s: str(s),
        )
        # 过期的被 unset（None），新鲜的保持 none
        assert states.count("none") == 1
        assert None in states
