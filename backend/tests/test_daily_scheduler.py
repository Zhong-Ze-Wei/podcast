"""Budget, recovery, time boundaries and authenticated manual operations."""
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from app.api.daily_reports import daily_reports_bp
from app.services import daily_report_service as daily
from tests.auth_helpers import make_auth_app, add_user, auth_headers
from tests.test_daily_reports import setup_db, fake_llm

NOW = datetime(2026, 11, 6, 0, 6, tzinfo=daily.HONG_KONG)
DAY = "2026-11-05"


def test_retry_after_real_card_failure_and_empty_legacy_cache(monkeypatch):
    db = setup_db()
    calls = Mock(side_effect=RuntimeError("temporary"))
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", calls)
    report = daily.generate_previous_day(db, NOW)
    assert report["editions"]["beta1"]["status"] == "degraded"
    assert calls.call_count == 3 and db.daily_notes.count_documents({}) == 0
    calls.side_effect = fake_llm
    assert daily.generate_previous_day(db, NOW + timedelta(minutes=59)) is None
    assert daily.generate_previous_day(db, NOW + timedelta(hours=1))["editions"]["beta1"]["status"] == "ready"
    assert db.daily_notes.count_documents({}) == 3
    db.daily_notes.update_many({}, {"$set": {"notes": {}}})
    calls.reset_mock()
    assert daily.DailyReportService(db).build(DAY)["editions"]["beta1"]["status"] == "ready"
    assert calls.call_count >= 4


@pytest.mark.parametrize("value", [{}, {"items": []}, {"items": [{}]}])
def test_empty_synthesis_respects_limit_across_restarts(monkeypatch, value):
    db = setup_db()
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    empty = Mock(return_value=value)
    monkeypatch.setattr(daily.DailyReportService, "_synthesize", empty)
    for minute in range(0, 24 * 60 - 6, 5):
        daily.generate_previous_day(db, NOW + timedelta(minutes=minute))
    assert empty.call_count == daily.MAX_AUTO_DAILY_ATTEMPTS
    assert db.daily_reports.find_one({"date": DAY})["auto_attempts"] == 4
    assert daily.DailyReportService(db).archive() == []


def test_timezones_and_midnight_cutoff(monkeypatch):
    for tz in (None, timezone.utc):
        instant = datetime(2026, 11, 5, 16, 4, tzinfo=tz)
        assert daily.default_report_date(instant) == DAY
        assert not daily.should_run_daily_report(instant)
        assert daily.should_run_daily_report(instant + timedelta(minutes=1))
        assert daily.generate_previous_day(setup_db(), instant) is None
    db = setup_db()
    first, second, third = db.episodes._data
    first["published"] = datetime(2026, 11, 5, 15, 59, 59)
    second["published"] = datetime(2026, 11, 5, 16)
    third["published"] = "2026-11-04T16:00:00Z"
    rows = daily.DailyReportService(db).collect(DAY)[1]
    assert [row["episode_id"] for row in rows] == [str(first["_id"]), str(third["_id"])]


def test_cross_midnight_catchup_and_one_issue_per_tick(monkeypatch):
    db = setup_db()
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    db.episodes._data[0]["published"] += timedelta(days=1)
    later = NOW + timedelta(days=1)
    assert daily.generate_previous_day(db, later, lookback_days=3)["date"] == "2026-11-06"
    assert db.daily_reports.count_documents({}) == 1
    assert daily.generate_previous_day(db, later, lookback_days=3)["date"] == DAY
    assert daily.generate_previous_day(db, later + timedelta(minutes=5), lookback_days=3) is None
    assert db.daily_reports.count_documents({}) == 2


@pytest.mark.parametrize("success", [True, False])
def test_one_late_material_update_preserves_published_on_failure(monkeypatch, success):
    db = setup_db()
    late = db.episodes._data.pop()
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    first = daily.generate_previous_day(db, NOW)
    assert first["episode_count"] == 2
    db.episodes.insert_one(late)
    assert daily.generate_previous_day(db, NOW + timedelta(hours=11)) is None
    if not success:
        monkeypatch.setattr(daily.DailyReportService, "_synthesize", Mock(side_effect=RuntimeError("outage")))
    later = daily.generate_previous_day(db, NOW + timedelta(hours=13))
    assert later["episode_count"] == 3
    assert bool(later.get("preserved_previous")) != success
    assert daily.DailyReportService(db).read(DAY)["episode_count"] == (3 if success else 2)
    assert daily.generate_previous_day(db, NOW + timedelta(hours=14)) is None


def test_manual_and_automatic_lease_conflict_and_recovery(monkeypatch):
    app = make_auth_app((daily_reports_bp, "/api"))
    app.db = setup_db()
    admin = auth_headers(add_user(app.db, "admin@example.org", role="admin"))
    app.config.update(AI_ANALYSIS_ENABLED=True)
    client = app.test_client()
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    with daily._publication_slot(app.db, DAY):
        assert daily.generate_previous_day(app.db, NOW) is None
        assert client.post("/api/daily-reports/generate", headers=admin, json={"date": DAY}).status_code == 409
    assert client.post("/api/daily-reports/generate", headers=admin, json={"date": DAY}).status_code == 200
    assert daily.generate_previous_day(app.db, NOW + timedelta(hours=14)) is None
    assert app.db.daily_reports.count_documents({}) == 1


def test_ai_freeze_covers_both_paths_and_keeps_reading(monkeypatch):
    app = make_auth_app((daily_reports_bp, "/api"))
    app.db = setup_db()
    app.config.update(AI_ANALYSIS_ENABLED=True)
    app.db.settings.insert_one({"_id": "ai_analysis", "enabled": False})
    admin = auth_headers(add_user(app.db, "admin@example.org", role="admin"))
    with app.app_context():
        assert daily.generate_previous_day(app.db, NOW) is None
    client = app.test_client()
    assert client.post("/api/daily-reports/generate", headers=admin, json={"date": DAY}).status_code == 423
    assert client.get("/api/daily-reports", headers=admin).status_code == 200
    assert app.db.daily_report_runs.count_documents({}) == 0


def test_repair_skips_verified_and_ignores_bad_json(monkeypatch):
    service = daily.DailyReportService(setup_db())
    call = Mock(return_value=[])
    monkeypatch.setattr(service, "_chat_json", call)
    data = {"items": [{"episode_id": "a", "evidence_verified": True}]}
    service._repair_evidence(data, {"a": {}}, lambda *args: True)
    assert not call.called
    data["items"][0]["evidence_verified"] = False
    service._repair_evidence(data, {"a": {"title": "Test", "body": "Text"}}, lambda *args: True)
    assert call.call_count == 1
    assert not data["items"][0]["evidence_verified"]


def test_start_only_once_per_flask_app(monkeypatch):
    app = make_auth_app()
    factory = Mock()
    monkeypatch.setattr(daily.threading, "Thread", factory)
    assert daily.start_daily_report_scheduler(app) is daily.start_daily_report_scheduler(app)
    factory.return_value.start.assert_called_once()


def test_valid_empty_cards_do_not_trip_circuit_breaker(monkeypatch):
    db = setup_db()
    last = dict(db.episodes._data[-1])
    last.pop("_id")
    last.update(guid="rss:other", published=datetime(2026, 11, 5, 1))
    db.episodes.insert_one(last)
    empty = {"findings": [], "opinions": [], "signals": []}
    valid = {"findings": [{"claim": "news"}], "opinions": None, "signals": []}
    cards = Mock(side_effect=[empty, empty, empty, valid])
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", cards)
    editor = Mock(return_value={"items": [{"title": "news"}]})
    monkeypatch.setattr(daily.DailyReportService, "_synthesize", editor)
    for i in range(2):
        result = daily.DailyReportService(db).build(DAY)
        assert result["editions"]["beta1"]["status"] == "ready"
        assert len(editor.call_args.args[1]) == 1
    assert cards.call_count == 4


def test_stale_lease_cannot_publish_or_release_its_replacement(monkeypatch):
    db = setup_db()
    service = daily.DailyReportService(db)
    previous = daily._publication_slot(db, DAY)
    old = previous.__enter__()
    db.daily_report_runs.update_one(old, {"$set": {"lease_until": datetime(2001, 1, 1)}})
    with daily._publication_slot(db, DAY) as current:
        with pytest.raises(daily.ReportBusy):
            service._publish({"date": DAY}, old)
        previous.__exit__(None, None, None)
        assert db.daily_report_runs.find_one(current)
        assert db.daily_reports.count_documents({}) == 0
