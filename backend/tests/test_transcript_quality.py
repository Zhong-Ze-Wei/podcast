# -*- coding: utf-8 -*-
from app.services.transcript_quality_service import analyze_transcript, collapse_repeated_phrases


def test_repeated_rolling_caption_is_flagged_bad():
    text = "Meme coins supposedly have perfect " * 3 + "regulatory clarity. " * 3 + "If you want to buy a meme coin, you can do so. " * 3
    quality = analyze_transcript(text, "Vlad Tenev on Private Investing")
    assert quality["status"] == "bad"
    assert "repeated_phrases" in quality["flags"]


def test_normal_transcript_is_ok():
    quality = analyze_transcript("今天我们聊了 AI 模型的推理成本，以及它对创业公司的影响。", "AI 创业复盘")
    assert quality["status"] == "ok"


def test_collapse_repeated_phrases_reduces_triplicates():
    text = "Meme coins supposedly have perfect " * 3 + "regulatory clarity."
    cleaned = collapse_repeated_phrases(text)
    assert cleaned.count("Meme coins supposedly have perfect") == 1
