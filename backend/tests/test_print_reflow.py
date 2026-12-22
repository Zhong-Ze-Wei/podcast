"""Final print metrics can vary across the Chinese fonts installed on each OS."""
from unittest.mock import Mock

import pytest

from app.services.briefing_report_pdf import _fit_print_columns


def render(columns, *results):
    sources = [{"id": "S1", "title": "First source"}, {"id": "S2", "title": "Second source"}]
    report = {"variant": "overview", "sources": sources, "sections": [], "title": "Report"}
    browser = Mock()
    browser.measure.side_effect = ({"pages": pages} for pages in results)
    return _fit_print_columns(browser, report, columns, 2, "https://example.org", "paper", "")


def metric(used, available=300, overflow=False):
    return {"available": available, "overflow": overflow, "columns": used}


def card(n):
    return {"kind": "insight", "id": f"c{n}", "source_id": f"S{n}", "text": "One complete thought."}


@pytest.mark.parametrize("final", [metric([302]), metric([300], overflow=True)])
def test_final_measurement_reflows_only_the_overfull_column_and_updates_sources(final):
    columns = [[[card(1)]], [[card(2)]]]
    html = render(columns, [metric([275]), final], [metric([275]), metric([0])])
    assert 'data-card-id="c1"' in html and 'data-card-id="c2"' not in html
    assert 'data-selected-count="1" data-omitted-count="1"' in html
    assert 'data-source-id="S1"' in html and 'data-source-id="S2"' not in html
    assert "One complete thought." in html


def test_reflow_removes_dependent_original_and_preserves_other_column():
    original = {**card(2), "id": "original-c2", "original_quote": True, "original_item_id": "c2"}
    columns = [[[card(1)], [card(2)]], [[original], []]]
    html = render(columns, [metric([250, 310]), metric([30, 0])], [metric([250, 0]), metric([0, 0])])
    assert "original-c2" not in html and 'data-card-id="c1"' in html
    assert columns[1][0] == []


def test_never_silently_exports_a_blank_page_for_unfit_content():
    with pytest.raises(RuntimeError, match="超出纸面"):
        render([[[card(1)]]], [metric([301.5])])
