# -*- coding: utf-8 -*-
"""日报与「文稿检索/问答」API。"""
from datetime import date as calendar_date

from flask import Blueprint, Response, current_app, request

from .decorators import current_owner_id, require_auth, require_role
from .utils import success_response, error_response
from ..services.ai_control import AI_DISABLED_MESSAGE, is_ai_analysis_enabled
from ..services.daily_report_service import DailyReportService, ReportBusy
from ..services.daily_digest import DailyDigest
from ..services.transcript_search_service import TranscriptSearchService
from ..services.transcript_chunk_service import TranscriptChunkService


daily_reports_bp = Blueprint("daily_reports", __name__)


def _db():
    return current_app.db


def _valid_report_date(value):
    try:
        return calendar_date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def _private_result(data):
    response, status = success_response(data)
    response.headers["Cache-Control"] = "private, no-store"
    return response, status


@daily_reports_bp.get("/daily-reports/live")
@require_auth
def live_brief():
    return _private_result(DailyDigest(_db()).live())


@daily_reports_bp.route("/daily-reports", methods=["GET"])
@require_auth
def get_daily_report():
    """只读获取已保存的发现日报；?date=YYYY-MM-DD。"""
    date_str = request.args.get("date")
    if date_str and not _valid_report_date(date_str):
        return error_response("日期须为 YYYY-MM-DD", "INVALID_DATE", 400)
    force = request.args.get("force") in ("1", "true", "yes")
    if force:
        return error_response("请通过生成接口更新日报", "USE_DAILY_GENERATION", 405)
    service = DailyDigest(_db()) if request.args.get("digest") == "1" else DailyReportService(_db())
    return _private_result(service.read(date_str))


@daily_reports_bp.route("/daily-reports/archive", methods=["GET"])
@require_auth
def daily_archive():
    service = DailyDigest(_db()) if request.args.get("digest") == "1" else DailyReportService(_db())
    return _private_result({"issues": service.archive()})


@daily_reports_bp.route("/daily-reports/pdf", methods=["GET"])
@require_auth
def daily_pdf():
    """Export the selected published issue as one continuous page."""
    date_str = request.args.get("date")
    if date_str is not None and not _valid_report_date(date_str):
        return error_response("日期须为 YYYY-MM-DD", "INVALID_DATE", 400)
    report = DailyReportService(_db()).read(date_str)
    edition = report["editions"].get("beta1") or {}
    if edition.get("status") != "ready" or not edition.get("items"):
        return error_response("这期日报尚未发布", "DAILY_REPORT_NOT_PUBLISHED", 404)

    from ..services.daily_report_pdf import create_daily_pdf

    base_url = current_app.config.get("PODCAST_PUBLIC_URL") or request.url_root
    try:
        pdf = create_daily_pdf(report, base_url, lang=request.args.get("lang"))
    except (ImportError, OSError, RuntimeError):
        current_app.logger.exception("Could not export daily report %s", report["date"])
        return error_response("日报 PDF 暂时无法导出，请稍后再试", "DAILY_PDF_EXPORT_FAILED", 503)
    return Response(pdf, mimetype="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="PodMaster-Daily-{report["date"]}.pdf"',
        "Cache-Control": "private, no-store",
    })


@daily_reports_bp.route("/daily-reports/generate", methods=["POST"])
@require_role("admin")
def generate_daily_report():
    from datetime import date
    from ..services.daily_report_service import default_report_date

    data = request.get_json(silent=True)
    target = (data.get("date") if isinstance(data, dict) else None) or default_report_date()
    try:
        if date.fromisoformat(target).isoformat() != target or target > default_report_date():
            raise ValueError
    except (TypeError, ValueError):
        return error_response("请选择已结束的日期（YYYY-MM-DD）", "INVALID_DATE", 400)
    if not is_ai_analysis_enabled():
        return error_response(AI_DISABLED_MESSAGE, "AI_ANALYSIS_DISABLED", 423)
    try:
        return success_response(DailyReportService(_db()).get(target, force=True))
    except ReportBusy:
        return error_response("这期日报正在编辑，请稍后查看。", "DAILY_REPORT_BUSY", 409)


@daily_reports_bp.route("/search/transcripts", methods=["GET"])
@require_auth
def search_transcripts():
    """grep 式检索转录文稿；?q=关键词&limit=20。"""
    query = (request.args.get("q") or "").strip()
    if not query:
        return success_response({"results": []})
    try:
        limit = max(1, min(int(request.args.get("limit", 20)), 50))
    except (TypeError, ValueError):
        limit = 20
    results = TranscriptSearchService(_db(), owner_id=current_owner_id()).search(query, limit=limit)
    return success_response({"query": query, "results": results})


def _ask_settings():
    from datetime import date

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ValueError("请提供问题")
    question = payload.get("question")
    question = question.strip() if isinstance(question, str) else ""
    if not question or len(question) > 4000:
        raise ValueError("问题长度须为 1 至 4000 字")
    try:
        limit = max(1, min(int(payload.get("limit", 8)), 20))
    except (TypeError, ValueError):
        limit = 8
    history = [
        {"role": item["role"], "content": item["content"][:8000]}
        for item in (payload.get("history") if isinstance(payload.get("history"), list) else [])[-8:]
        if isinstance(item, dict) and item.get("role") in ("user", "assistant") and isinstance(item.get("content"), str)
    ]
    episode_id = payload.get("episode_id") or None
    doc_type = payload.get("scope") or None
    issue = payload.get("issue")
    if not isinstance(episode_id, (str, type(None))) or doc_type not in (None, "episode", "briefing", "daily", "episode_analysis"):
        raise ValueError("问答范围无效")
    if issue is not None:
        if not isinstance(issue, dict) or episode_id:
            raise ValueError("问答范围无效")
        start, kind = issue.get("start"), issue.get("type")
        try:
            if date.fromisoformat(start).isoformat() != start:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("期刊日期无效")
        if (doc_type, kind) not in (("daily", "day"), ("briefing", "week"), ("briefing", "month")):
            raise ValueError("期刊范围无效")
        issue = {"start": start, "type": kind}
    return {"question": question, "limit": limit, "history": history,
            "episode_id": episode_id, "doc_type": doc_type, "issue": issue}


@daily_reports_bp.route("/search/ask", methods=["POST"])
@require_auth
def ask_transcripts():
    """用转录文稿回答问题（AI 基于检索片段作答并给出处）。"""
    try:
        settings = _ask_settings()
    except ValueError as error:
        return error_response(str(error), "INVALID_QUESTION", 400)
    result = TranscriptSearchService(_db(), owner_id=current_owner_id()).ask(**settings)
    return success_response(result)


@daily_reports_bp.route("/search/ask/stream", methods=["POST"])
@require_auth
def ask_transcripts_stream():
    """流式版问答（SSE）：sources 事件带引用，delta 事件带增量文本，done 结束。"""
    try:
        settings = _ask_settings()
    except ValueError as error:
        return error_response(str(error), "INVALID_QUESTION", 400)

    from flask import Response, current_app

    # 生成器在响应返回后执行（app context 已弹出），必须自带 context
    app = current_app._get_current_object()
    owner_id = current_owner_id()

    def generate():
        import json as json_module

        def event(kind, data):
            return f"event: {kind}\ndata: {json_module.dumps(data, ensure_ascii=False)}\n\n"

        try:
            with app.app_context():
                for kind, data in TranscriptSearchService(_db(), owner_id=owner_id).ask_stream(**settings):
                    if kind == "sources":
                        yield event("sources", {"citations": data})
                    elif kind == "delta" and data:
                        yield event("delta", {"text": data})
        except Exception:
            app.logger.exception("Transcript answer stream failed")
            yield event("error", {"message": "问答暂时不可用，请稍后重试。"})
        yield event("done", {})

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@daily_reports_bp.route("/search/episode-context/<episode_id>", methods=["GET"])
@require_auth
def search_episode_context(episode_id):
    """单集问答上下文：主人翁人物卡（声纹真名优先）+ 要点摘要（复用 AI 摘要）。"""
    from ..services.qa_documents_service import episode_context

    refresh = request.args.get("refresh") in ("1", "true", "yes")
    try:
        return success_response(episode_context(_db(), episode_id, refresh=refresh))
    except ValueError as error:
        return error_response(str(error), "EPISODE_NOT_FOUND", 404)


@daily_reports_bp.route("/search/status", methods=["GET"])
@require_auth
def search_status():
    """检索索引状态：多少期节目、多少个 chunk。"""
    return success_response(TranscriptChunkService(_db()).stats())


@daily_reports_bp.route("/search/reindex", methods=["POST"])
@require_role("admin")
def reindex_search():
    """重建文稿 chunk 索引（新增/更新文稿后也可调用）。"""
    created = TranscriptChunkService(_db()).ensure_index(force=True)
    return success_response({"created_chunks": created, **TranscriptChunkService(_db()).stats()})
