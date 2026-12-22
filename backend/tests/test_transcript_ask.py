# -*- coding: utf-8 -*-
"""问答链路：跨语言检索合并、日期注入上下文、SSE 流式事件序列。"""
import json
from datetime import datetime

from bson import ObjectId

from app.services.transcript_search_service import TranscriptSearchService
from tests.conftest import MockDB


def _row(chunk_id, episode_id, score=1, title="T", feed="F"):
    return {"chunk_id": chunk_id, "episode_id": episode_id, "title": title,
            "feed": feed, "text": "x", "score": score, "snippet": "s"}


class TestRetrieveBilingual:
    def test_cjk_question_always_expands(self, monkeypatch):
        db = MockDB()
        service = TranscriptSearchService(db)
        calls = {"search": [], "expand": 0}

        monkeypatch.setattr(service, "_search_once", lambda q, *args, **kw: (
            calls["search"].append(q), [_row("c1", str(ObjectId()))]
        )[1])
        monkeypatch.setattr(
            service, "_expanded_terms",
            lambda question, bilingual=False: (calls.__setitem__("expand", calls["expand"] + 1), "NVIDIA 英伟达")[-1],
        )
        monkeypatch.setattr(service, "_attach_published", lambda rows: None)

        service.retrieve("最近谁聊过英伟达？")
        assert calls["expand"] == 1, "中文提问必须做跨语言扩展"

    def test_non_cjk_with_hits_skips_expansion(self, monkeypatch):
        db = MockDB()
        service = TranscriptSearchService(db)
        calls = {"expand": 0}

        monkeypatch.setattr(service, "_search_once", lambda q, *args, **kw: [_row(f"c{i}", str(ObjectId())) for i in range(5)])
        monkeypatch.setattr(
            service, "_expanded_terms",
            lambda question, bilingual=False: (calls.__setitem__("expand", calls["expand"] + 1), "")[-1],
        )
        monkeypatch.setattr(service, "_attach_published", lambda rows: None)

        service.retrieve("who discussed NVIDIA supply chain")
        assert calls["expand"] == 0, "英文提问且结果充足时不做扩展"

    def test_results_merged_and_deduped(self, monkeypatch):
        db = MockDB()
        service = TranscriptSearchService(db)
        first = [_row("c1", "e1", score=5)]
        second = [_row("c1", "e1", score=9), _row("c2", "e2", score=3)]
        responses = iter([first, second])

        monkeypatch.setattr(service, "_search_once", lambda q, *args, **kw: next(responses))
        monkeypatch.setattr(service, "_expanded_terms", lambda question, bilingual=False: "NVIDIA")
        monkeypatch.setattr(service, "_attach_published", lambda rows: None)

        rows = service.retrieve("英伟达")
        assert [r["chunk_id"] for r in rows] == ["c1", "c2"], "重复 chunk 只留一个"


class TestPublishedDates:
    def test_dates_attached_to_context_and_citations(self):
        db = MockDB()
        episode_id = ObjectId()
        published = datetime(2026, 11, 1)
        db.episodes._data.append({"_id": episode_id, "published": published})
        service = TranscriptSearchService(db)

        rows = [_row("c1", str(episode_id))]
        service._attach_published(rows)
        assert rows[0]["published"] == "2026-11-01"

        context, citations = service.build_context(rows)
        assert "2026-11-01" in context
        assert citations[0]["published"] == "2026-11-01"


class TestAskStreamEvents:
    def test_stream_yields_sources_then_deltas(self, monkeypatch):
        db = MockDB()
        service = TranscriptSearchService(db)
        rows = [_row("c1", str(ObjectId()))]

        monkeypatch.setattr(service, "retrieve", lambda q, limit=12, **kw: rows)
        monkeypatch.setattr(
            service, "_build_messages",
            lambda question, passages, history, plan: ([], rows[:1], "ctx"),
        )

        import app.services.llm_client as llm_module

        closed = []

        class FakeClient:
            def close(self):
                closed.append(True)

            def chat_stream(self, messages):
                yield "英伟达 "
                yield "供应链"

        monkeypatch.setattr(llm_module, "get_llm_client", lambda task=None: FakeClient())

        events = list(service.ask_stream("英伟达", history=[]))
        assert closed == [True]
        assert events[0][0] == "sources"
        assert events[0][1][0]["chunk_id"] == "c1"
        assert "".join(text for kind, text in events[1:]) == "英伟达 供应链"

    def test_no_hits_explains_next_step(self, monkeypatch):
        db = MockDB()
        service = TranscriptSearchService(db)
        monkeypatch.setattr(service, "retrieve", lambda q, limit=12, **kw: [])
        events = list(service.ask_stream("whatever"))
        assert events[0] == ("sources", [])
        assert events[1][0] == "delta"
        assert "没有找到相关文稿" in events[1][1]
