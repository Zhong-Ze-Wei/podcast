# -*- coding: utf-8 -*-
"""local_auto 语言路由：中文 → paraformer，英文 → qwen + 语言锁定 + 分片时长。"""
import sys
from types import SimpleNamespace, ModuleType

from bson import ObjectId

from app.services import local_asr_service
from app.services.transcription_service import (
    _episode_asr_language,
    _resolve_local_auto,
    TRANSCRIPTION_PROVIDER_LOCAL_PARAFORMER,
    TRANSCRIPTION_PROVIDER_LOCAL_QWEN,
)
from tests.conftest import MockDB


def _episode(language_hint=None, title="普通英文标题", feed_id=None):
    doc = {
        "_id": ObjectId(),
        "title": title,
        "feed_id": feed_id or ObjectId(),
    }
    return doc


def _db_with_episode(feed_language=None, title="普通英文标题"):
    """建 MockDB + 一期剧集；feed 的 language 可指定。"""
    db = MockDB()
    episode = _episode(title=title)
    feed = {"_id": episode["feed_id"], "title": "Some Feed"}
    if feed_language:
        feed["language"] = feed_language
    db.feeds._data.append(feed)
    return db, episode


class TestEpisodeLanguage:
    def test_feed_language_zh_wins(self):
        db, episode = _db_with_episode("zh-cn", title="English Title")
        assert _episode_asr_language(db, episode) == "zh"

    def test_feed_language_en_wins(self):
        db, episode = _db_with_episode("en-US", title="中文标题也按英文")
        assert _episode_asr_language(db, episode) == "en"

    def test_title_cjk_heuristic_when_feed_has_no_language(self):
        db, episode = _db_with_episode(None, title="小Lin说金融")
        assert _episode_asr_language(db, episode) == "zh"
        db, episode = _db_with_episode(None, title="Dwarkesh Patel on AI")
        assert _episode_asr_language(db, episode) == "en"


class TestLocalAutoRouting:
    def test_zh_routes_to_paraformer(self):
        db, episode = _db_with_episode("zh")
        provider, language = _resolve_local_auto(db, episode, None)
        assert provider == TRANSCRIPTION_PROVIDER_LOCAL_PARAFORMER
        assert language == "zh"

    def test_en_routes_to_qwen(self):
        db, episode = _db_with_episode("en-US")
        provider, language = _resolve_local_auto(db, episode, None)
        assert provider == TRANSCRIPTION_PROVIDER_LOCAL_QWEN
        assert language == "en"


class TestCapswriterLanguageMapping:
    def _capture(self, monkeypatch, engine, language):
        captured = {}

        def fake_sync(path, url, **kwargs):
            captured.update(kwargs, url=url)
            return SimpleNamespace(text="ok", tokens=[], timestamps=[])

        # vendor SDK 依赖 numpy（宿主测试环境未装），用桩模块替代真实导入
        stub = ModuleType("vendor.capswriter_asr")
        stub.transcribe_file_sync = fake_sync
        monkeypatch.setitem(sys.modules, "vendor.capswriter_asr", stub)
        local_asr_service.transcribe_capswriter("/tmp/a.mp3", engine=engine, language=language)
        return captured

    def test_qwen_maps_iso_code_to_unified_and_sets_seg_duration(self, monkeypatch):
        captured = self._capture(monkeypatch, engine="qwen", language="en")
        assert captured["language"] == "english"
        assert captured["seg_duration"] == local_asr_service.QWEN_SEG_DURATION

    def test_qwen_unknown_language_means_auto_no_lock(self, monkeypatch):
        captured = self._capture(monkeypatch, engine="qwen", language=None)
        assert "language" not in captured

    def test_qwen_chinese_keeps_auto_to_avoid_translation(self, monkeypatch):
        """zh 不传 language：language 语义偏译入语言，中文锁会把英文段翻成中文。"""
        captured = self._capture(monkeypatch, engine="qwen", language="zh")
        assert "language" not in captured
        assert captured["seg_duration"] == local_asr_service.QWEN_SEG_DURATION

    def test_paraformer_never_sends_language_or_seg_duration(self, monkeypatch):
        captured = self._capture(monkeypatch, engine="paraformer", language="zh")
        assert "language" not in captured
        assert "seg_duration" not in captured
