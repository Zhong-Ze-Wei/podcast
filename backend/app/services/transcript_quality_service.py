# -*- coding: utf-8 -*-
"""转录稿质量检查：滚动字幕重复、语言/文字与节目标题明显不符等。

- `analyze_transcript` 返回 quality 标记，不修改原文；
- `collapse_repeated_phrases` 是可选的清理器（保留原文哈希由调用方负责）。
"""
import re

_CJK = re.compile(r"[\u3400-\u9fff]")
_LATIN = re.compile(r"[A-Za-z]")
_ODD_SCRIPTS = re.compile(r"[\u0600-\u06FF\u0900-\u097F\u0980-\u09FF\u0E00-\u0E7F\u0590-\u05FF]")


def _tokens(text):
    return (text or "").split()


def _repeated_token_ratio(tokens):
    """连续重复短语覆盖的 token 占比（只算相邻重复，不把全文高频词当重复）。"""
    if len(tokens) < 6:
        return 0.0
    marked = set()
    for n in range(3, 9):
        i = 0
        while i <= len(tokens) - n:
            phrase = tokens[i:i + n]
            j = i + n
            count = 1
            while tokens[j:j + n] == phrase:
                count += 1
                j += n
            if count >= 3:
                marked.update(range(i, j))
                i = j
            else:
                i += 1
    return len(marked) / max(1, len(tokens))


def _max_consecutive_repeat(tokens, max_n=8):
    """返回 (phrase, count)：连续重复次数最多的 3–8 词短语。"""
    best_phrase, best_count = "", 1
    i = 0
    while i < len(tokens):
        for n in range(min(max_n, len(tokens) - i), 2, -1):
            phrase = tokens[i:i + n]
            j = i + n
            count = 1
            while tokens[j:j + n] == phrase:
                count += 1
                j += n
            if count > best_count:
                best_phrase, best_count = " ".join(phrase), count
        i += 1
    return best_phrase, best_count


def analyze_transcript(text, title=""):
    """返回 {status: ok|suspect|bad, flags:[], repeated_phrase, repeated_count}。

    bad：明显不可信，默认不进入检索/日报；suspect：可使用但提示复核。
    """
    text = text or ""
    tokens = _tokens(text)
    flags = []
    repeated_phrase, repeated_count = _max_consecutive_repeat(tokens)
    if repeated_count >= 3 and len(repeated_phrase.split()) >= 3:
        repeated_chars = (repeated_count - 1) * len(repeated_phrase)
        if repeated_chars / max(1, len(text)) >= 0.15:
            flags.append("repeated_phrases")
    if _repeated_token_ratio(tokens) >= 0.12:
        flags.append("repeated_phrases")
    odd = len(_ODD_SCRIPTS.findall(text))
    title_latin = len(_LATIN.findall(title or ""))
    if odd >= 50 and odd / max(1, len(text)) >= 0.2 and title_latin >= 3:
        flags.append("script_mismatch")
    status = "bad" if flags else "ok"
    return {
        "status": status,
        "flags": flags,
        "repeated_phrase": repeated_phrase,
        "repeated_count": repeated_count,
        "length": len(text),
    }


def collapse_repeated_phrases(text, max_n=8):
    """把连续重复 3 次以上的 3–8 词短语折叠为一次，返回清理后的文本。"""
    tokens = _tokens(text)
    if len(tokens) < 6:
        return text
    result = list(tokens)
    i = 0
    while i < len(result):
        matched = False
        for n in range(min(max_n, len(result) - i), 2, -1):
            phrase = result[i:i + n]
            j = i + n
            count = 1
            while result[j:j + n] == phrase:
                count += 1
                j += n
            if count >= 3:
                result[i:j] = phrase
                matched = True
                break
        i += 1 if not matched else 1
    return " ".join(result)
