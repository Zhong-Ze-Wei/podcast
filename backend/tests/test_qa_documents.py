# -*- coding: utf-8 -*-
"""文档问答层：报告入索引、scope 过滤、单集上下文（人物/要点）。"""
import json
import os
from datetime import datetime

from bson import ObjectId

from app.services.qa_documents_service import (
    _report_text,
    ensure_report_index,
    episode_context,
)
from app.services.transcript_chunk_service import TranscriptChunkService
from app.services.transcript_search_service import TranscriptSearchService
from tests.conftest import MockDB


def _report_doc(tmp_path, report_id="r1", mode="core", label="2026.11.02 — 11.08 周报", items=None):
    items = items if items is not None else [{
        "title": "要点", "source_title": "某节目", "feed": "某频道",
        "start": 65, "text": "英伟达的供应链讨论 NVIDIA supply chain",
    }]
    data = {"sections": [{"items": items}]}
    file_path = os.path.join(tmp_path, f"{report_id}.json")
    with open(file_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=True)  # ensure_ascii 避免 Windows 编码坑
    return {
        "_id": ObjectId(), "report_id": report_id, "mode": mode,
        "path": os.path.relpath(file_path, os.path.join(os.getcwd(), ".runtime", "briefing-reports"))
        if False else file_path,  # 直接给绝对路径，_runtime_path 找得到就返回
        "title": label, "period": {"label": label, "end": "2026-11-08"},
    }


class TestReportIndex:
    def test_report_becomes_briefing_chunks(self, tmp_path):
        db = MockDB()
        report = _report_doc(str(tmp_path))
        db.briefing_reports._data.append(report)
        created = ensure_report_index(db)
        assert created > 0
        chunk = db.transcript_chunks.find_one({"doc_type": "briefing", "doc_id": "r1"})
        assert chunk is not None
        assert "NVIDIA" in chunk["text"]
        assert chunk["published"] == "2026-11-08"

    def test_scope_filters(self, tmp_path, monkeypatch):
        monkeypatch.setattr("app.services.qa_documents_service.ANALYSIS_RUNTIME_DIR", str(tmp_path / "empty"))
        db = MockDB()
        report = _report_doc(str(tmp_path))
        db.briefing_reports._data.append(report)
        db.transcript_chunks._data.append({
            "chunk_id": "ep1", "episode_id": ObjectId(), "episode_id_str": "e111",
            "title": "单集", "feed": "F", "text": "NVIDIA supply chain talk",
        })
        ensure_report_index(db)
        service = TranscriptChunkService(db)
        # doc_type=briefing 只命中报告轨道
        briefing_hits = service.search("NVIDIA", limit=5, doc_type="briefing")
        assert briefing_hits and all(row["doc_type"] == "briefing" for row in briefing_hits)
        # episode_id 只命中所指单集
        episode_hits = service.search("NVIDIA", limit=5, episode_id="e111")
        assert episode_hits and all(row["episode_id"] == "e111" for row in episode_hits)
        # 不加 scope 两条轨道都可见
        all_hits = service.search("NVIDIA", limit=10)
        assert {row["doc_type"] for row in all_hits} == {"episode", "briefing"}


class TestEpisodeContext:
    def test_speaker_names_win_without_llm(self, monkeypatch):
        db = MockDB()
        episode_id = ObjectId()
        db.episodes._data.append({
            "_id": episode_id, "title": "E",
            "speaker_names": {"Speaker0": "张三", "Speaker1": "李四"},
        })
        def no_llm(*args, **kwargs):
            raise AssertionError("有声纹真名不应调 LLM（人物与要点都不该走到模型）")

        monkeypatch.setattr("app.services.llm_client.get_llm_client", no_llm)
        # 无摘要且文稿太短：要点允许为空，但不允许调 LLM
        db.transcripts._data.append({"episode_id": episode_id, "text": "短", "segments": []})
        context = episode_context(db, str(episode_id))
        names = {p["name"] for p in context["people"]}
        assert names == {"张三", "李四"}

    def test_existing_summary_reused_for_digest(self, monkeypatch):
        db = MockDB()
        episode_id = ObjectId()
        db.episodes._data.append({"_id": episode_id, "title": "E"})
        db.transcripts._data.append({"episode_id": episode_id, "text": "长文稿" * 100})
        db.summaries._data.append({"episode_id": episode_id, "content": "已有AI摘要：英伟达分析"})

        def no_llm(*args, **kwargs):
            raise AssertionError("已有摘要时不应调 LLM")

        monkeypatch.setattr("app.services.llm_client.get_llm_client", no_llm)
        context = episode_context(db, str(episode_id))
        assert "英伟达分析" in context["digest"]


class TestAskScopePassThrough:
    def test_ask_stream_episode_scope_passes_filter(self, monkeypatch, tmp_path):
        db = MockDB()
        service = TranscriptSearchService(db)
        captured = {}

        def fake_retrieve(question, limit=12, episode_id=None, doc_type=None, **_):
            captured.update(episode_id=episode_id, doc_type=doc_type)
            return [{
                "chunk_id": "c1", "episode_id": "e1", "title": "T", "feed": "F",
                "text": "x", "score": 1, "snippet": "s",
            }]

        monkeypatch.setattr(service, "retrieve", fake_retrieve)

        class FakeStreamClient:
            def close(self):
                pass

            def chat_stream(self, messages):
                return iter(["好的"])

        monkeypatch.setattr("app.services.llm_client.get_llm_client",
                            lambda task=None: FakeStreamClient())
        events = list(service.ask_stream("问点什么", episode_id="e1"))
        assert captured["episode_id"] == "e1"
        assert events[0][0] == "sources"
        assert events[0][1][0]["doc_type"] == "episode"


def test_qa_only_retrieves_briefings_owned_by_signed_in_account(monkeypatch, tmp_path):
    monkeypatch.setattr("app.services.qa_documents_service.ANALYSIS_RUNTIME_DIR", str(tmp_path))
    db = MockDB()
    for report_id, owner in (("report-a", "alice"), ("report-b", "bob")):
        db.briefing_reports.insert_one({"report_id": report_id, "owner_id": owner})
        db.transcript_chunks.insert_one({
            "chunk_id": report_id,
            "doc_type": "briefing",
            "doc_id": report_id,
            "text": "NVIDIA supply chain",
        })

    for owner, expected in (("alice", ["report-a"]), ("bob", ["report-b"]), ("carol", [])):
        search = TranscriptChunkService(db, owner_id=owner)
        assert [hit["doc_id"] for hit in search.search("NVIDIA", doc_type="briefing")] == expected
        assert [hit["doc_id"] for hit in search.search("NVIDIA")] == expected


def test_continuation_search_keeps_the_prior_subject_and_date(monkeypatch, tmp_path):
    monkeypatch.setattr("app.services.qa_documents_service.ANALYSIS_RUNTIME_DIR", str(tmp_path / "empty"))
    db = MockDB()
    for date in ("2026-11-03", "2026-11-05"):
        db.daily_reports.insert_one({"schema": 2, "date": date, "editions": {"beta1": {
            "status": "ready", "items": [{"title": "NVIDIA supply chain", "finding": "GPU investments"}],
        }}})
    service = TranscriptSearchService(db)
    monkeypatch.setattr(service, "_expanded_terms", lambda *_a, **_kw: "")
    first = {"role": "user", "content": "2026-11-03 的日报提到 NVIDIA 了吗？"}
    rows = service.retrieve("这个观点有什么依据？", history=[first], doc_type="daily")
    assert rows and {row["doc_id"] for row in rows} == {"daily:2026-11-03"}
    assert service.plan("What's happening with Tesla?", [first])["time_range"] is None
    assert service.plan("这个观点有什么依据？", [first])["context_query"] == first["content"]
    scoped = service.retrieve("这期最值得记住的三个要点是什么？", doc_type="daily",
                              issue={"type": "day", "start": "2026-11-05"})
    assert {row["doc_id"] for row in scoped} == {"daily:2026-11-05"}
    assert all(row["episode_id"] is None for row in scoped)


def test_scoped_briefing_respects_report_ownership_and_returns_exact_issue(monkeypatch, tmp_path):
    db = MockDB()
    monkeypatch.setattr("app.services.briefing_store.visible_report_owners", lambda owner: [owner])
    for id_, owner, start in [
        ("chosen", "mine", "2026-11-02"),
        ("old", "mine", "2026-10-26"),
        ("other", "other-user", "2026-11-02"),
    ]:
        report = _report_doc(str(tmp_path), report_id=id_)
        report.update(owner_id=owner, period={"type": "week", "start": start, "end": "2026-11-08"})
        db.briefing_reports.insert_one(report)

    service = TranscriptSearchService(db, owner_id="mine")
    rows = service.retrieve("这期最值得记住的要点", doc_type="briefing", issue={"type": "week", "start": "2026-11-02"})
    assert {row["doc_id"] for row in rows} == {"chosen"}
    _, [source] = service.build_context(rows)
    assert (source["period_type"], source["period_start"], source["doc_mode"]) == ("week", "2026-11-02", "core")


def test_daily_index_names_source_episodes_and_keeps_only_verified_excerpts():
    from app.services.qa_documents_service import ensure_daily_index

    db = MockDB()
    db.daily_reports.insert_one({"schema": 2, "date": "2026-11-12", "editions": {"beta1": {
        "status": "ready", "headline": "A new chip", "summary": "A focus on bandwidth",
        "items": [
            {"title": "First discovery", "finding": "A chip is planned", "source": {"title": "The bandwidth episode", "feed": "The Science Show"},
             "evidence": "Verifiable transcript", "evidence_verified": True, "evidence_kind": "transcript"},
            {"title": "Second discovery", "evidence": "Unsupported guess", "evidence_verified": False},
        ],
    }}})
    assert ensure_daily_index(db)
    chunk = db.transcript_chunks.find_one({"doc_type": "daily"})
    assert "来源节目：The Science Show · The bandwidth episode" in chunk["text"]
    assert "文稿摘录：Verifiable transcript" in chunk["text"]
    assert "Unsupported guess" not in chunk["text"]
