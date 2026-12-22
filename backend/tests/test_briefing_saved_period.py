"""缓存指纹变化不能让已发布的自然周期报告消失，也不能混入其他账号或周期。"""
from copy import deepcopy
from datetime import datetime
import uuid

from app.services.briefing_modes_service import BriefingModesService
from tests.auth_helpers import add_user, auth_headers, make_auth_app
from tests.test_briefing_scope import scope_service, add_episode, TEXT


def publish(modes, scope, mode="connections", generated_at="2026-10-01T15:30:00+00:00", **changes):
    report = {"id": uuid.uuid4().hex, "owner_id": modes.owner_id, "mode": mode,
              "corpus_id": "previous-material", "selection_key": "previous-analysis-policy",
              "period": deepcopy(scope["period"]), "generated_at": generated_at,
              "sections": [{"items": [{"id": "saved-view", "text": "已付费生成的原报告", "evidence": []}]}],
              "sources": [], **changes}
    modes.report_service.store.publish(report, "content-modes-v1/reports")
    return report


def test_saved_month_survives_configuration_material_and_interest_changes_without_model_call(tmp_path, monkeypatch):
    collector = scope_service(tmp_path)
    episode, _ = add_episode(collector.db, datetime(2026, 9, 29), "september", TEXT)
    modes = BriefingModesService(owner_id=collector.owner_id, report_service=collector.report_service, scope_service=collector)
    before = collector.collect("month", "2026-09-01")
    saved = publish(modes, before)
    path = modes.root / "reports" / (saved["id"] + ".json")
    original = path.read_bytes()
    collector.db.transcripts.update_one({"episode_id": episode["_id"]}, {"$set": {"text": TEXT + "已补全字幕。"}})
    current = collector.collect("month", "2026-09-01", ["机器人"])
    monkeypatch.setattr(collector.report_service.lab, "_model_call", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Reading saved reports must not call a model")))
    displayed = modes.snapshot(scope=current)["reports"]["connections"]
    assert displayed["id"] == saved["id"]
    assert displayed["sections"] == saved["sections"]
    assert displayed["period"] == saved["period"]
    assert displayed["matches_current_selection"] is False
    assert path.read_bytes() == original


def test_saved_report_lookup_does_not_cross_account_period_type_or_month(tmp_path):
    collector = scope_service(tmp_path)
    modes = BriefingModesService(owner_id=collector.owner_id, report_service=collector.report_service)
    scope = collector.collect("month", "2026-09-01")
    publish(modes, scope, owner_id="another-owner")
    publish(modes, scope, owner_id=None)
    publish(modes, scope, period={**scope["period"], "type": "week"})
    publish(modes, scope, period={**scope["period"], "start": "2026-08-01"})
    assert modes.snapshot(scope=scope)["reports"]["connections"] is None


def test_exact_selection_is_preferred_and_otherwise_the_latest_saved_version_is_used(tmp_path):
    collector = scope_service(tmp_path)
    modes = BriefingModesService(owner_id=collector.owner_id, report_service=collector.report_service)
    scope = collector.collect("month", "2026-09-01")
    matching = publish(modes, scope, selection_key=scope["selection_key"])
    newest = publish(modes, scope, generated_at="2026-10-02T15:30:00+00:00")
    assert modes.snapshot(scope=scope)["reports"]["connections"]["id"] == matching["id"]
    scope["selection_key"] = "changed-again"
    assert modes.snapshot(scope=scope)["reports"]["connections"]["id"] == newest["id"]


def test_reader_defaults_to_latest_published_issue_and_keeps_unpublished_dates(tmp_path, monkeypatch):
    from app.api import briefing_reports

    app = make_auth_app((briefing_reports.briefing_reports_bp, "/api/briefing-reports"))
    user = add_user(app.db, "archivist@example.com")
    collector = scope_service(tmp_path, app.db, str(user["_id"]))
    modes = BriefingModesService(owner_id=collector.owner_id, report_service=collector.report_service)
    monkeypatch.setattr(briefing_reports, "_scope_service", lambda owner: collector)
    client = app.test_client()
    add_episode(collector.db, datetime(2026, 10, 9), "unpublished-october", TEXT)
    september = collector.collect("month", "2026-09-01")
    report = publish(modes, september, mode="core")
    publish(modes, september, mode="quotes")
    publish(modes, collector.collect("month", "2026-10-01"), owner_id="another-owner")
    publish(modes, collector.collect("week", "2026-10-05"), mode="core")

    def issue(query):
        response = client.get(f"/api/briefing-reports/modes?period_type=month&{query}", headers=auth_headers(user))
        assert response.status_code == 200
        return response.json["data"]

    latest = issue("prefer_published=1")
    assert latest["period"]["start"] == "2026-09-01"
    assert latest["reports"]["core"]["id"] == report["id"]
    periods = {period["start"]: period["published_modes"] for period in latest["periods"]}
    assert periods["2026-09-01"] == ["core", "quotes"]
    assert periods["2026-10-01"] == []
    assert issue("prefer_published=1&period_start=2026-10-01")["reports"]["core"] is None
    assert issue("")["period"]["start"] == "2026-10-01"
