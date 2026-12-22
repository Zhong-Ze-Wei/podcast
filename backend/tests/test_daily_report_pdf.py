from app.api.daily_reports import daily_reports_bp
from app.services import daily_report_pdf
from app.services.daily_report_service import DailyReportService
from tests.auth_helpers import add_user, auth_headers, make_auth_app


def published(date):
    return {"schema": 2, "date": date, "editions": {"beta1": {
        "status": "ready", "headline": "已发布标题 <test>", "summary": "导读内容",
        "items": [
            {"title": "本期第一条", "finding": "正文", "why_it_matters": "解释",
             "evidence": "已核对的原话 &#8217; &lt;img src=example&gt;", "evidence_verified": True, "evidence_kind": "transcript",
             "source": {"episode_id": "abc", "feed": "播客", "title": "节目标题"}},
            {"title": "最后一条", "evidence": "未核对的引文", "evidence_verified": False},
        ],
    }}}


def test_export_reads_the_selected_published_issue_without_triggering_generation(monkeypatch):
    app = make_auth_app((daily_reports_bp, "/api"))
    app.config["PODCAST_PUBLIC_URL"] = "https://example.com/podcast"
    user = add_user(app.db, "reader@example.com", "viewer")
    headers = auth_headers(user)
    for date in ("2026-11-10", "2026-11-17"):
        app.db.daily_reports.insert_one(published(date))
    unpublished = published("2026-11-18")
    unpublished["editions"]["beta1"]["status"] = "degraded"
    app.db.daily_reports.insert_one(unpublished)

    def fail(*args, **kwargs):
        raise AssertionError("Export must not generate any reports")

    exported = []
    monkeypatch.setattr(DailyReportService, "get", fail)
    monkeypatch.setattr(daily_report_pdf, "create_daily_pdf",
                        lambda report, base, lang: exported.append((report["date"], base, lang)) or b"%PDF-fixture")
    http = app.test_client()
    endpoint = "/api/daily-reports/pdf"
    assert http.get(endpoint).status_code == 401
    assert http.get(f"{endpoint}?date=2026-02-30", headers=headers).status_code == 400
    assert http.get(f"{endpoint}?date=2026-11-11", headers=headers).status_code == 404
    assert http.get(f"{endpoint}?date=2026-11-18", headers=headers).status_code == 404
    assert not exported
    response = http.get(f"{endpoint}?date=2026-11-10&lang=en", headers=headers)
    assert response.status_code == 200
    assert response.mimetype == "application/pdf"
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.headers["Content-Disposition"] == 'attachment; filename="PodMaster-Daily-2026-11-10.pdf"'
    assert response.data == b"%PDF-fixture"
    assert http.get(endpoint, headers=headers).status_code == 200
    assert exported == [("2026-11-10", "https://example.com/podcast", "en"),
                        ("2026-11-17", "https://example.com/podcast", None)]


def test_long_report_html_contains_all_findings_and_only_verified_quotes():
    content = daily_report_pdf._issue_html(published("2026-11-10"), "https://example.com/podcast/", "zh")
    assert "已发布标题 &lt;test&gt;" in content
    assert "已核对的原话 ’ &lt;img src=example&gt;" in content
    assert "未核对的引文" not in content
    assert 'href="#finding-2"' in content and 'id="finding-2"' in content and "最后一条" in content
    assert 'href="https://example.com/podcast/episodes/abc"' in content
    assert "period_type=day&amp;period_start=2026-11-10" in content
