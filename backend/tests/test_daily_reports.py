# -*- coding: utf-8 -*-
"""发现日报的结构与文稿检索/问答。"""
from datetime import datetime

from app.services.daily_report_service import DailyReportService
from app.services.transcript_search_service import TranscriptSearchService
from tests.conftest import MockDB


def setup_db():
    db = MockDB()
    feed = {"title": "科技早知道", "type": "rss"}
    db.feeds.insert_one(feed)
    published = datetime(2026, 11, 5, 2, 0)  # UTC → 香港 10:00，属于 2026-11-05
    episodes = [
        ("OpenAI 发布新模型", "今天我们聊 OpenAI 的新模型，算力是关键。Sam Altman 认为推理成本会下降 10 倍。"),
        ("英伟达芯片供应链", "英伟达的 GPU 供应链依然紧张，数据中心需求旺盛。"),
        ("播客创业复盘", "创业公司如何融资？这位 CEO 认为现金流最重要。"),
    ]
    for index, (title, text) in enumerate(episodes):
        episode = {
            "feed_id": feed["_id"], "guid": f"youtube:v{index}", "title": title,
            "summary": text[:40], "content": "", "published": published,
            "duration": 1800, "status": "transcribed", "has_transcript": True,
        }
        db.episodes.insert_one(episode)
        db.transcripts.insert_one({
            "episode_id": episode["_id"], "text": text,
            "segments": [{"start": 12, "end": 20, "text": text}], "source": "test",
        })
    return db


def fake_llm(prompt):
    if "发现日报" in prompt:
        return {"headline": "昨天的三个新发现", "summary": "发现摘要",
                "items": [{"title": "模型发布", "finding": "OpenAI 发布新模型", "why_it_matters": "成本下降",
                           "evidence": "推理成本会下降 10 倍", "episode_id": "", "confidence": "high"}]}
    return {
        "findings": [{"claim": "推理成本会下降", "evidence": "推理成本会下降 10 倍", "why": "影响应用成本"}],
        "opinions": [{"speaker": "Sam Altman", "stance": "推理成本会下降", "evidence": "推理成本会下降 10 倍", "topic": "AI 成本"}],
        "signals": [{"thread": "推理成本", "new_development": "新模型发布", "open_question": "价格会降多少"}],
    }


def test_build_has_only_discovery_edition(monkeypatch):
    service = DailyReportService(setup_db())
    monkeypatch.setattr(DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    report = service.build("2026-11-05")
    assert set(report["editions"]) == {"beta1"}
    edition = report["editions"]["beta1"]
    assert edition["name"] == "发现日报"
    assert edition["status"] == "ready"
    assert edition["layout"] == "discovery"
    assert edition["items"]


def test_build_empty_day_is_honest(monkeypatch):
    db = setup_db()
    service = DailyReportService(db)
    monkeypatch.setattr(DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    report = service.build("2026-10-01")
    assert report["episode_count"] == 0
    assert all(edition["status"] == "empty" for edition in report["editions"].values())


def test_search_finds_matching_transcript():
    service = TranscriptSearchService(setup_db())
    results = service.search("英伟达 芯片")
    assert results
    assert "英伟达" in results[0]["snippet"] or "芯片" in results[0]["snippet"]


def test_ask_falls_back_to_passages_when_model_unavailable(monkeypatch):
    import app.services.llm_client as llm_client

    def boom(*args, **kwargs):
        raise RuntimeError("no model in test")

    monkeypatch.setattr(llm_client, "get_llm_client", boom)
    result = TranscriptSearchService(setup_db()).ask("英伟达的供应链怎么样")
    assert result["citations"]
    assert result["answer"]


def test_generate_previous_day_is_idempotent(monkeypatch):
    from app.services.daily_report_service import HONG_KONG, generate_previous_day

    db = setup_db()
    monkeypatch.setattr(DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    now = datetime(2026, 11, 6, 0, 6, tzinfo=HONG_KONG)
    report = generate_previous_day(db, now)
    assert report["date"] == "2026-11-05"
    assert db.daily_reports.find_one({"date": "2026-11-05"}) is not None
    assert generate_previous_day(db, now) is None


def test_repair_evidence_uses_verified_quote(monkeypatch):
    service = DailyReportService(setup_db())
    materials = {"ep1": {"title": "t", "body": "英伟达的 GPU 供应链依然紧张，数据中心需求旺盛。"}}
    data = {"items": [{"finding": "供应链紧张", "episode_id": "ep1", "evidence": "模型编的引文"}]}

    def evidence_ok(evidence, episode_id):
        return bool(evidence) and evidence in materials[episode_id]["body"]

    monkeypatch.setattr(service, "_chat_json", lambda prompt: {"evidences": [{"index": "0", "evidence": "英伟达的 GPU 供应链依然紧张"}]})
    service._repair_evidence(data, materials, evidence_ok)
    assert data["items"][0]["evidence"] == "英伟达的 GPU 供应链依然紧张"
    assert data["items"][0]["evidence_verified"] is True
    assert data["items"][0]["evidence_repaired"] is True


def test_cached_editions_are_filtered_for_reading_and_qa():
    from app.services.qa_documents_service import _daily_text

    db = setup_db()
    db.daily_reports.insert_one({
        "date": "2026-11-05",
        "schema": 2,
        "editions": {
            "beta1": {"status": "ready", "items": [{"finding": "保留此发现"}]},
            "beta2": {"headline": "旧观点"},
            "beta3": {"headline": "旧线索"},
        },
    })
    stored = db.daily_reports.find_one({"date": "2026-11-05"})
    assert _daily_text(stored) == "保留此发现"
    report = DailyReportService(db).get("2026-11-05")
    assert report["cached"]
    assert set(report["editions"]) == {"beta1"}


def test_archive_and_missing_day_do_not_generate(monkeypatch):
    db = setup_db()
    service = DailyReportService(db)
    for date, status, findings in [
        ("2026-11-03", "ready", [{"title": "Old"}]),
        ("2026-11-04", "degraded", [{"title": "Fallback"}]),
        ("2026-11-05", "ready", [{"title": "Choice"}]),
        ("2026-11-06", "ready", []),
    ]:
        db.daily_reports.insert_one({"schema": 2, "date": date, "editions": {"beta1": {
            "status": status, "headline": date, "items": findings,
        }}})

    def no_generation(*args):
        raise AssertionError("Archive browsing must not generate an edition")

    monkeypatch.setattr(service, "build", no_generation)
    assert [item["date"] for item in service.archive()] == ["2026-11-05", "2026-11-03"]
    assert service.read()["date"] == "2026-11-05"
    assert service.read("2026-11-04")["editions"]["beta1"]["status"] == "degraded"
    assert service.read("2026-11-02")["status"] == "unpublished"
    assert db.daily_reports.count_documents({}) == 4


def test_failed_regeneration_preserves_published_edition(monkeypatch):
    db = setup_db()
    service = DailyReportService(db)
    target = "2026-11-05"
    db.daily_reports.insert_one({"schema": 2, "date": target, "editions": {
        "beta1": {"status": "ready", "items": [{"title": "Original"}]},
    }})
    monkeypatch.setattr(service, "build", lambda day: {"date": day, "editions": {"beta1": {"status": "degraded"}}})
    assert service.get(target, force=True)["preserved_previous"]
    assert service.read(target)["editions"]["beta1"]["items"] == [{"title": "Original"}]


def test_build_degraded_fallback_does_not_crash(monkeypatch):
    service = DailyReportService(setup_db())

    def fail_synthesize(self, edition, materials, notes_by_episode):
        raise RuntimeError("upstream LLM timeout")

    monkeypatch.setattr(DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    monkeypatch.setattr(DailyReportService, "_synthesize", fail_synthesize)
    report = service.build("2026-11-05")
    edition = report["editions"]["beta1"]
    assert edition["status"] == "degraded"
    assert edition["degraded"] is True
    assert len(edition["items"]) == 3
    assert edition["items"][0]["title"]


def test_generate_previous_day_waits_for_materials_instead_of_locking_empty(monkeypatch):
    from app.services.daily_report_service import HONG_KONG, generate_previous_day

    db = MockDB()
    feed = {"title": "科技早知道", "type": "rss"}
    db.feeds.insert_one(feed)
    monkeypatch.setattr(DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))

    # 00:06 订阅尚未拉回昨天节目：不应写入空文档锁死日期
    early = datetime(2026, 11, 6, 0, 6, tzinfo=HONG_KONG)
    assert generate_previous_day(db, early) is None
    assert db.daily_reports.find_one({"date": "2026-11-05"}) is None

    # 早上 07:30 订阅同步完成后，补生成应自动成功发布
    episode = {
        "feed_id": feed["_id"], "guid": "rss:late-ep", "title": "OpenAI 发布新模型",
        "summary": "推理成本会下降 10 倍。", "content": "",
        "published": datetime(2026, 11, 5, 2, 0),
        "duration": 1200, "status": "transcribed", "has_transcript": True,
    }
    db.episodes.insert_one(episode)
    db.transcripts.insert_one({
        "episode_id": episode["_id"], "text": "推理成本会下降 10 倍。",
        "segments": [], "source": "test",
    })
    morning = datetime(2026, 11, 6, 7, 30, tzinfo=HONG_KONG)
    report = generate_previous_day(db, morning)
    assert report is not None
    assert report["editions"]["beta1"]["status"] == "ready"
    assert generate_previous_day(db, morning) is None


def test_generate_previous_day_recovers_from_empty_and_retries_degraded_after_cooldown(monkeypatch):
    from app.services.daily_report_service import HONG_KONG, generate_previous_day, should_run_daily_report

    assert should_run_daily_report(datetime(2026, 11, 6, 0, 4, tzinfo=HONG_KONG)) is False
    assert should_run_daily_report(datetime(2026, 11, 6, 0, 5, tzinfo=HONG_KONG)) is True
    assert should_run_daily_report(datetime(2026, 11, 6, 9, 30, tzinfo=HONG_KONG)) is True

    db = setup_db()
    # 历史遗留的 empty 文档不应阻止后续自动补生成
    db.daily_reports.insert_one({
        "date": "2026-11-05", "schema": 2,
        "editions": {"beta1": {"status": "empty", "items": []}},
    })
    monkeypatch.setattr(DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    calls = {"n": 0}

    def flaky_synthesize(self, edition, materials, notes_by_episode):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient 503")
        return {
            "headline": "补跑成功", "summary": "恢复",
            "items": [{"title": "模型发布", "finding": "OpenAI 发布新模型", "why_it_matters": "降本",
                       "evidence": "推理成本会下降 10 倍", "episode_id": materials[0]["episode_id"], "confidence": "high"}],
        }

    monkeypatch.setattr(DailyReportService, "_synthesize", flaky_synthesize)
    t1 = datetime(2026, 11, 6, 0, 10, tzinfo=HONG_KONG)
    first = generate_previous_day(db, t1)
    assert first["editions"]["beta1"]["status"] == "degraded"
    assert first["auto_attempts"] == 1

    # 冷却期内不重复打 LLM
    t2 = datetime(2026, 11, 6, 0, 30, tzinfo=HONG_KONG)
    assert generate_previous_day(db, t2) is None
    assert calls["n"] == 1

    # 冷却期满后自动重试并发布成功
    t3 = datetime(2026, 11, 6, 1, 20, tzinfo=HONG_KONG)
    second = generate_previous_day(db, t3)
    assert second["editions"]["beta1"]["status"] == "ready"
    assert calls["n"] == 2
    assert generate_previous_day(db, datetime(2026, 11, 6, 3, 0, tzinfo=HONG_KONG)) is None
