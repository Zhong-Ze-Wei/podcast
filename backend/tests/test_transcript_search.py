# -*- coding: utf-8 -*-
"""问答查询规划：时间范围与意图识别。"""
from datetime import datetime

from app.services.transcript_search_service import detect_intent, parse_time_range


def test_parse_time_range_chinese_expressions():
    now = datetime(2026, 11, 8, 10, 0)
    assert parse_time_range("昨天有什么新发现？", now) == {"from": "2026-11-07", "to": "2026-11-07"}
    assert parse_time_range("过去一周关于 AI 的观点", now) == {"from": "2026-11-02", "to": "2026-11-08"}
    assert parse_time_range("最近30天英伟达的消息", now) == {"from": "2026-10-10", "to": "2026-11-08"}
    assert parse_time_range("2026-10-01 的节目", now) == {"from": "2026-10-01", "to": "2026-10-01"}
    assert parse_time_range("随便聊聊", now) is None


def test_detect_intent():
    assert detect_intent("比较 A 和 B 的观点") == "compare"
    assert detect_intent("最近的趋势怎么样") == "trend"
    assert detect_intent("有哪些主要观点") == "digest"
    assert detect_intent("推荐几期关于 AI 的节目") == "recommend"
    assert detect_intent("英伟达的 CEO 是谁") == "lookup"


def test_verify_claims_marks_supported_and_invalid_citations():
    from app.services.transcript_search_service import TranscriptSearchService
    from tests.conftest import MockDB

    service = TranscriptSearchService(MockDB())
    citations = [{"index": 1}]
    passages = [{"text": "英伟达的 GPU 供应链依然紧张，数据中心需求旺盛。"}]
    payload = {"claims": [
        {"text": "英伟达 GPU 供应链紧张", "citation_ids": [1]},
        {"text": "火星殖民计划已经启动", "citation_ids": [1]},
        {"text": "无效引用", "citation_ids": [9]},
    ]}
    result = service._verify_claims(payload, citations, passages)
    assert result["claims"][0]["citation_verified"] is True
    assert result["claims"][1]["citation_verified"] is False
    assert result["claims"][2]["citation_verified"] is False
