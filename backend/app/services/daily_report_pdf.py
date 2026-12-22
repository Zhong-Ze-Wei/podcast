"""Typeset a published daily issue on one measured, continuous PDF page."""
from functools import lru_cache
from html import unescape
from math import ceil
from pathlib import Path
from urllib.parse import quote, urlencode

from jinja2 import Environment, FileSystemLoader


_TEMPLATES = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parent.parent / "templates"),
    autoescape=True,
)
_TEMPLATES.filters["decode_entities"] = unescape
# Keep the PDF MediaBox within the 200-inch range supported by common readers.
_MAX_HEIGHT = 18_800  # CSS px at 96 dpi
_LABELS = {
    "zh": {
        "title": "播客日报", "overview": "本期导读", "contents": "本期目录", "findings": "本期发现",
        "count": "{count} 条发现", "why": "为什么重要", "source": "节目来源", "online": "在线阅读本期",
        "transcript": "已核对的文稿摘录", "show_notes": "已核对的节目简介摘录", "verified": "已核对的摘录",
    },
    "en": {
        "title": "Podcast Daily", "overview": "In this issue", "contents": "Contents", "findings": "Findings",
        "count": "{count} findings", "why": "Why it matters", "source": "Source episode", "online": "Read this issue online",
        "transcript": "Verified transcript excerpt", "show_notes": "Verified show notes excerpt", "verified": "Verified excerpt",
    },
}


def _issue_html(report, base_url, lang):
    lang = "en" if (lang or "").lower().startswith("en") else "zh"
    labels = _LABELS[lang]
    date = report["date"]
    edition = report["editions"]["beta1"]
    base = base_url.rstrip("/")
    query = urlencode({"period_type": "day", "period_start": date, "mode": "core"})
    return _TEMPLATES.get_template("daily_report_pdf.html").render(
        lang=lang, labels=labels, date=date, issue_url=f"{base}/briefing?{query}",
        edition=edition, episode_base=f"{base}/episodes/", path_part=lambda value: quote(str(value), safe=""),
    )


@lru_cache(maxsize=12)
def _render_pdf(html):
    from weasyprint import CSS, HTML
    from weasyprint.text.fonts import FontConfiguration

    def reject_resource(url):
        raise ValueError("Daily PDF does not load external resources")

    document = HTML(string=html, url_fetcher=reject_resource)
    fonts = FontConfiguration()

    def render(height):
        page_size = CSS(string=f"@page {{ size: 160mm {height}px; }}")
        return document.render(stylesheets=[page_size], font_config=fonts)

    probe = render(_MAX_HEIGHT)
    end = probe.pages[0].anchors.get("report-end")
    if len(probe.pages) != 1 or not end or end[1] + 28 > _MAX_HEIGHT:
        raise RuntimeError("Daily report exceeds the maximum single-page height")
    # A footer anchor measures the laid-out text including its wrapping and fonts.
    final = render(ceil(end[1]) + 28)
    if len(final.pages) != 1 or "report-end" not in final.pages[0].anchors:
        raise RuntimeError("Daily PDF did not fit on one page")
    return final.write_pdf()


def create_daily_pdf(report, base_url, lang=None):
    return _render_pdf(_issue_html(report, base_url, lang))
