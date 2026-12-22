# -*- coding: utf-8 -*-
"""转写 UI 策略：auto 兜底 local_auto、ASR 可达性门禁、providers 列表新顺序。"""
from flask import Flask
from bson import ObjectId

from app.api import transcripts
from app.models.episode import Episode
from app.services.transcription_service import (
    _resolve_transcription_provider,
    TRANSCRIPTION_PROVIDER_LOCAL_AUTO,
    TRANSCRIPTION_PROVIDER_OFFICIAL,
    local_asr_available,
)
from tests.conftest import MockDB


def make_app(**config):
    app = Flask(__name__)
    app.config.update(
        TRANSCRIPTION_DEFAULT_PROVIDER="official",
        TRANSCRIPTION_CLOUD_ENABLED=False,
        MEDIA_ROOT=".",
        WHISPER_MODEL="base",
        TRANSCRIPTION_DEFAULT_LANGUAGE="auto",
        TRANSCRIPTION_AI_NORMALIZE_ENABLED=False,
    )
    app.config.update(config)
    app.register_blueprint(transcripts.transcripts_bp, url_prefix="/api/transcripts")
    return app


def _episode(transcript_url=None):
    return {"_id": ObjectId(), "title": "E", "transcript_url": transcript_url,
            "audio_url": "https://x/a.mp3", "guid": "youtube:abc"}


class TestAutoFallback:
    def test_auto_prefers_official_when_available(self):
        assert _resolve_transcription_provider("auto", _episode("https://t")) == TRANSCRIPTION_PROVIDER_OFFICIAL

    def test_auto_falls_back_to_local_auto_without_official(self):
        """无官方字幕时不再报"无可用方式"，落到语言路由本地 ASR。"""
        assert _resolve_transcription_provider("auto", _episode(None)) == TRANSCRIPTION_PROVIDER_LOCAL_AUTO


class TestAsrReachability:
    def test_available_reads_cached_probe(self, monkeypatch):
        from app.services import transcription_service as ts

        monkeypatch.setattr(ts, "_asr_check_cache",
                            {"at": 0.0, "result": {"paraformer": False, "qwen": True, "spk": False}})
        monkeypatch.setattr(ts, "local_asr_reachable", lambda: {"paraformer": False, "qwen": True, "spk": False})
        assert local_asr_available({"paraformer", "qwen"}) is True
        assert local_asr_available({"paraformer"}) is False

    def test_unreachable_gate_blocks_create(self, monkeypatch):
        from app.services import transcription_service as ts

        monkeypatch.setattr(ts, "local_asr_reachable",
                            lambda: {"paraformer": False, "qwen": False, "spk": False})
        db = MockDB()
        episode_id = ObjectId()
        db.episodes._data.append({
            "_id": episode_id, "title": "E", "transcript_url": None,
            "audio_url": "https://x/a.mp3", "guid": "youtube:abc",
            "status": Episode.STATUS_NEW,
        })
        monkeypatch.setattr(transcripts, "get_db", lambda: db)

        app = make_app()
        with app.test_client() as client:
            resp = client.post(f"/api/transcripts/{episode_id}", json={"provider": "local_auto"})
        body = resp.get_json()
        assert resp.status_code == 400
        assert body.get("error_code") == "ASR_SERVICE_UNREACHABLE"


class TestProvidersOrdering:
    def test_local_auto_first_and_whisper_sinks(self):
        from app.services.episode_query_service import EpisodeQueryService

        db = MockDB()
        service = EpisodeQueryService(db, media_root=".", cloud_enabled=False, ai_enabled=True, can_process=True)
        providers = service._providers(_episode(), has_audio=False)
        ids = [p["id"] for p in providers]
        assert ids[0] == "official"
        assert ids[1] == "local_auto", "智能路由引擎应排在本地引擎首位"
        assert ids.index("local_whisper") > ids.index("local_spk"), "Whisper 系是遗留选项应沉底"

    def test_unreachable_asr_marks_providers(self, monkeypatch):
        from app.services import transcription_service as ts
        from app.services.episode_query_service import EpisodeQueryService

        monkeypatch.setattr(ts, "local_asr_reachable",
                            lambda: {"paraformer": False, "qwen": False, "spk": False})
        db = MockDB()
        service = EpisodeQueryService(db, media_root=".", cloud_enabled=False, ai_enabled=True, can_process=True)
        providers = service._providers(_episode(), has_audio=False)
        by_id = {p["id"]: p for p in providers}
        assert by_id["local_auto"]["reason_code"] == "ASR_SERVICE_UNREACHABLE"
        assert by_id["local_auto"]["available"] is False
