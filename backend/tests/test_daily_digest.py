"""A live reader must not spend a generation attempt or publish an unfinished day."""
from datetime import datetime, timedelta
from unittest.mock import Mock

from app.api.daily_reports import daily_reports_bp
from app.services import daily_report_service as daily
from app.services.daily_digest import DailyDigest, run_daily_cycle
from tests.auth_helpers import make_auth_app, add_user, auth_headers
from tests.test_daily_reports import setup_db, fake_llm

NOON = datetime(2026, 11, 5, 12, tzinfo=daily.HONG_KONG)
MIDNIGHT = NOON + timedelta(hours=12)
DAY = "2026-11-05"


def test_live_is_read_only_orders_local_day_and_excludes_future(monkeypatch):
    db = setup_db()
    early, latest, future = db.episodes._data
    early["published"] = datetime(2026, 11, 4, 16)
    latest["published"] = "2026-11-05T03:59:00Z"
    future["published"] = datetime(2026, 11, 5, 4, 1)
    latest.update(summary="<p>A &amp; B</p>", audio_path="private", play_position=99)
    db.summaries.insert_one({"episode_id": early["_id"], "tldr": "A saved summary."})
    chat = Mock(side_effect=AssertionError("never generate on read"))
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", chat)
    live = DailyDigest(db).live(NOON)
    assert [r["time"] for r in live["items"]] == ["11:59", "00:00"]
    assert live["date"] == DAY and live["feed_count"] == 1
    assert live["items"][0]["excerpt"] == "A & B"
    assert live["items"][1]["excerpt"] == "A saved summary."
    assert live["items"][1]["kind"] == "summary"
    assert live["items"][0]["episode_id"] == str(latest["_id"])
    assert "audio_path" not in str(live) and "play_position" not in str(live)
    assert DailyDigest(db).live(NOON + timedelta(minutes=2))["episode_count"] == 3
    assert DailyDigest(db).live(MIDNIGHT)["items"] == []
    assert not chat.called
    for table in (db.daily_digests, db.daily_reports, db.daily_report_runs):
        assert table.count_documents({}) == 0


def test_midnight_archive_is_independent_of_ai_and_idempotent(monkeypatch):
    db = setup_db()
    chat = Mock(side_effect=RuntimeError("offline"))
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", chat)
    assert run_daily_cycle(db, MIDNIGHT) is None
    digest = DailyDigest(db)
    first = digest.read(DAY, MIDNIGHT)
    assert len(first["digest"]["items"]) == 3
    assert first["delivery"]["state"] == "scheduled"
    assert not chat.called
    assert db.daily_reports.count_documents({}) == 0
    report = run_daily_cycle(db, MIDNIGHT + timedelta(minutes=6))
    assert report["editions"]["beta1"]["status"] == "degraded"
    second = digest.read(DAY, MIDNIGHT + timedelta(minutes=10))
    assert second["delivery"]["state"] == "retry"
    assert first["digest"] == second["digest"]
    assert second["editions"]["beta1"]["items"]
    assert sum(a["date"] == DAY for a in digest.archive()) == 1
    chat.side_effect = fake_llm
    run_daily_cycle(db, MIDNIGHT + timedelta(minutes=67))
    published = digest.read(DAY, MIDNIGHT + timedelta(minutes=68))
    assert published["delivery"]["state"] == "ready"
    assert len(published["digest"]["items"]) == 3
    assert len([a for a in digest.archive() if a["date"] == DAY]) == 1
    assert daily.DailyReportService(db).archive()[0]["date"] == DAY


def test_late_arrivals_are_visible_but_archived_on_publication_day():
    db = setup_db()
    ep = db.episodes._data[1]
    ep.update(published=datetime(2026, 11, 4, 15, 25), created_at=datetime(2026, 11, 5, 2))
    db.episodes._data[0].update(created_at=datetime(2026, 11, 5, 2))
    service = DailyDigest(db)
    live = service.live(NOON)
    assert live["episode_count"] == 2
    assert [row["episode_id"] for row in live["arrivals"]] == [str(ep["_id"])]
    assert live["arrivals"][0]["published"].startswith("2026-11-04")
    assert service.live(MIDNIGHT)["arrivals"] == []
    service.archive_recent(MIDNIGHT)
    assert service.read("2026-11-04", MIDNIGHT)["digest"]["episode_count"] == 1
    assert service.read(DAY, MIDNIGHT)["digest"]["episode_count"] == 2


def test_oversize_day_has_an_explicit_total_and_only_public_fields():
    db = setup_db()
    for i in range(150):
        ep = db.episodes._data[0].copy()
        ep.pop("_id")
        db.episodes.insert_one({**ep, "guid": str(i), "play_position": 123, "audio_path": "private"})
    live = DailyDigest(db).live(NOON)
    assert live["episode_count"] == 153 and len(live["items"]) == 120
    assert "private" not in str(live)


def test_empty_day_and_title_only_then_late_material_do_not_block_ai(monkeypatch):
    db = setup_db()
    rows, db.episodes._data = db.episodes._data, []
    db.transcripts._data = []
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    digest = DailyDigest(db)
    now = MIDNIGHT + timedelta(minutes=6)
    assert run_daily_cycle(db, now) is None
    assert digest.read(DAY, now)["delivery"]["state"] == "no_episodes"
    assert digest.read(DAY, now)["digest"]["items"] == []
    db.episodes.insert_one({**rows[0], "summary": ""})
    assert run_daily_cycle(db, now + timedelta(minutes=5)) is None
    card = digest.read(DAY, now + timedelta(minutes=5))
    assert card["delivery"]["state"] == "no_text"
    assert card["digest"]["items"][0]["kind"] == "title"
    assert db.daily_report_runs.count_documents({}) == 0
    db.episodes._data[0]["summary"] = "A new description."
    assert run_daily_cycle(db, now + timedelta(minutes=10))["auto_attempts"] == 1
    assert digest.read(DAY, now + timedelta(minutes=10))["delivery"]["state"] == "ready"
    assert db.daily_digests.count_documents({"_id": DAY}) == 1


def test_ai_freeze_keeps_factual_brief_and_hides_private_state(monkeypatch):
    app = make_auth_app((daily_reports_bp, "/api"))
    app.db = setup_db()
    app.config.update(AI_ANALYSIS_ENABLED=False)
    chat = Mock()
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", chat)
    with app.app_context():
        run_daily_cycle(app.db, MIDNIGHT + timedelta(minutes=30))
        saved = DailyDigest(app.db).read(DAY, MIDNIGHT + timedelta(minutes=30))
        assert saved["delivery"]["state"] == "paused"
        assert len(saved["digest"]["items"]) == 3
    assert not chat.called
    assert app.db.daily_report_runs.count_documents({}) == 0
    assert app.db.daily_reports.count_documents({}) == 0


def test_api_only_authenticated_readers_no_model_and_old_contract(monkeypatch):
    app = make_auth_app((daily_reports_bp, "/api"))
    app.db = setup_db()
    client = app.test_client()
    headers = auth_headers(add_user(app.db, "reader@example.org", "viewer"))
    run_daily_cycle(app.db, MIDNIGHT)
    app.db.daily_report_runs.insert_one({"_id": DAY, "owner": "never-expose", "attempts": 1})
    for path in ("/live", "/archive?digest=1", f"?date={DAY}&digest=1"):
        endpoint = "/api/daily-reports" + path
        assert client.get(endpoint).status_code == 401
        response = client.get(endpoint, headers=headers)
        assert response.status_code == 200
        assert "no-store" in response.headers["Cache-Control"]
        assert "never-expose" not in response.get_data(as_text=True)
    assert client.get("/api/daily-reports/archive", headers=headers).json["data"]["issues"] == []
    assert client.get(f"/api/daily-reports?date={DAY}&digest=1", headers=headers).json["data"]["digest"]["episode_count"] == 3
    assert client.get("/api/daily-reports?date=wrong&digest=1", headers=headers).status_code == 400
    assert client.get("/api/daily-reports?digest=1", headers=headers).json["data"]["date"] == DAY
    assert client.post("/api/daily-reports/generate", headers=headers, json={"date": DAY}).status_code == 403


def test_failure_of_archive_does_not_stop_editor(monkeypatch):
    monkeypatch.setattr(DailyDigest, "archive_recent", Mock(side_effect=RuntimeError("temporary")))
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    assert run_daily_cycle(setup_db(), MIDNIGHT + timedelta(minutes=8))["editions"]["beta1"]["status"] == "ready"


def test_outage_does_not_spend_entire_daily_budget_before_breakfast(monkeypatch):
    db = setup_db()
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", Mock(side_effect=RuntimeError("offline")))
    attempts = []
    for hour in (0, 1, 2, 6, 7, 8, 12, 13, 15):
        now = MIDNIGHT + timedelta(hours=hour, minutes=6)
        if daily.generate_previous_day(db, now):
            attempts.append(hour)
    assert attempts == [0, 1, 7, 13]
    assert DailyDigest(db).read(DAY, now)["delivery"]["state"] == "exhausted"


def test_late_source_reaches_archive_without_overwriting_manual_publication(monkeypatch):
    db = setup_db()
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    last = db.episodes._data.pop()
    manual = daily.DailyReportService(db).get(DAY, force=True)
    assert run_daily_cycle(db, MIDNIGHT + timedelta(minutes=7)) is None
    db.episodes.insert_one(last)
    assert run_daily_cycle(db, MIDNIGHT + timedelta(hours=14)) is None
    doc = DailyDigest(db).read(DAY, MIDNIGHT + timedelta(hours=14))
    assert doc["generated_at"] == manual["generated_at"] and doc["episode_count"] == 2
    assert doc["digest"]["episode_count"] == 3


def test_no_blank_hijacks_latest_issue_even_when_yesterday_had_no_releases():
    db = setup_db()
    older_day = "2026-11-04"
    db.daily_reports.insert_one({"date": older_day, "schema": 2, "editions": {
        "beta1": {"status": "ready", "headline": "An actual issue", "items": [{"title": "a"}]}}})
    db.episodes._data = []
    digest = DailyDigest(db)
    digest.archive_recent(MIDNIGHT)
    assert digest.read(now=MIDNIGHT)["date"] == older_day
    assert [d["date"] for d in digest.archive()] == [older_day]
    assert not digest.live(MIDNIGHT)["previous"]["archived"]
    assert digest.read(DAY, MIDNIGHT + timedelta(hours=1))["delivery"]["state"] == "no_episodes"


def test_immediate_midnight_read_does_not_wait_for_a_worker_or_write():
    db = setup_db()
    digest = DailyDigest(db)
    now = MIDNIGHT + timedelta(seconds=1)
    assert digest.read(now=now)["digest"]["episode_count"] == 3
    assert digest.read(DAY, now)["digest"]["items"]
    assert digest.live(now)["previous"]["state"] == "scheduled"
    assert digest.archive(now)[0] == {"date": DAY, "digest_only": True, "episode_count": 3}
    assert not db.daily_digests.count_documents({})


def test_dirty_feed_and_non_numeric_durations_cannot_hide_valid_episodes(monkeypatch):
    db = setup_db()
    db.feeds._data[0]["title"] = {"localized": "title"}
    db.episodes._data[0].update(duration="45:30", title=["title"], summary=123)
    db.episodes._data[1].update(duration=float("inf"), summary=False, content=["bad"], description="Older field")
    db.episodes._data[2].update(summary="https://example.org/path", duration="N/A")
    db.transcripts._data[0]["text"] = {"text": "wrong"}
    db.transcripts._data[1]["text"] = None
    db.transcripts._data[2]["text"] = 100
    digest = DailyDigest(db)
    assert digest.live(NOON)["episode_count"] == 3
    assert [item["body"] for item in daily.DailyReportService(db).collect(DAY)[1]] == ["Older field"]
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", lambda self, prompt: fake_llm(prompt))
    assert run_daily_cycle(db, MIDNIGHT + timedelta(minutes=10))["episode_count"] == 1


def test_transcript_fallback_does_one_projected_read_for_all_missing_descriptions(monkeypatch):
    db = setup_db()
    for ep in db.episodes._data:
        ep.update(summary="", content="")
    query = Mock(wraps=db.transcripts.find)
    monkeypatch.setattr(db.transcripts, "find", query)
    live = DailyDigest(db).live(NOON)
    assert {i["kind"] for i in live["items"]} == {"transcript"}
    assert query.call_count == 1
    assert "segments" not in query.call_args.args[1]


def test_ai_disabled_outside_flask_and_manual_replacement_remain_final(monkeypatch):
    db = setup_db()
    db.settings.insert_one({"_id": "ai_analysis", "enabled": False})
    chat = Mock(side_effect=fake_llm)
    monkeypatch.setattr(daily.DailyReportService, "_chat_json", chat)
    assert run_daily_cycle(db, MIDNIGHT + timedelta(minutes=8)) is None and not chat.called
    db.settings.update_one({"_id": "ai_analysis"}, {"$set": {"enabled": True}})
    assert run_daily_cycle(db, MIDNIGHT + timedelta(minutes=13))
    manual = daily.DailyReportService(db).get(DAY, force=True)
    db.transcripts._data[0]["text"] += " new material"
    assert run_daily_cycle(db, MIDNIGHT + timedelta(hours=14)) is None
    assert daily.DailyReportService(db).read(DAY)["generated_at"] == manual["generated_at"]
