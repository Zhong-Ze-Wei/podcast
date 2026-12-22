"""本地 ASR 微服务客户端。

对接宿主机上的两个服务（Mac mini 常驻）：
- CapsWriter ASR Server（:6016 Paraformer 速度优先 / :6017 Qwen3-ASR 质量优先）
  通过 vendor/capswriter_asr SDK（WebSocket，s16le 转码走容器内 ffmpeg）。
- funasr_spk_server（:8767，FunASR + cam++，带说话人分离）
  按 examples/transcribe_media.py 的消息时序实现的精简客户端。

地址均可用环境变量覆盖：ASR_PARAFORMER_URL / ASR_QWEN_URL / ASR_SPK_URL。
"""
import asyncio
import base64
import hashlib
import json
import os

_SENTENCE_END = "。！？；!?.;"

# CapsWriter 服务端的语言是全称代码（LANGUAGE_MAP 键），ISO 短码会被静默当 auto
_LANGUAGE_CODES = {"en": "english", "en_us": "english", "en_uk": "english", "zh": "chinese"}

# qwen 4bit 在 <20s 分片上会丢失语言锁定（实测 15s 分片把英文转写成阿拉伯语），
# 30s 起稳定；paraformer 不受影响（纯中文模型，无语言参数）
QWEN_SEG_DURATION = 30.0


def _env_url(key, default):
    return os.getenv(key, default).strip() or default


def _tokens_to_segments(tokens, timestamps):
    """CapsWriter SDK 返回逐 token 时间戳；聚成句级 segments（{start,end,text}）。"""
    segments = []
    buf, start, last = [], None, None
    for token, ts in zip(tokens or [], timestamps or []):
        if start is None:
            start = ts
        buf.append(token)
        last = ts
        if token and token[-1] in _SENTENCE_END and len("".join(buf)) >= 8:
            segments.append({"start": round(start, 3), "end": round(last, 3), "text": "".join(buf)})
            buf, start = [], None
    if buf:
        segments.append({"start": round(start, 3), "end": round(last, 3), "text": "".join(buf)})
    return segments


def transcribe_capswriter(audio_path, engine="paraformer", language=None):
    """调用 CapsWriter 服务；返回 (text, segments, model_tag)。

    language 是 ISO 短码（en/zh…）。Qwen3-ASR 的 language 语义偏"译入语言"：
    - en → 传 english：等价"转写为英文原文"，且能锁住 4bit 模型在分片上的
      语言稳定性（实测 15s 分片不传 language 会把英文翻成阿拉伯语）；
    - zh → 不传：中文混英文的剧集传 chinese 会把英文段落翻译成中文，
      中文剧集本就路由到 paraformer，走到 qwen 时保持 auto 更安全。
    """
    from vendor.capswriter_asr import transcribe_file_sync

    if engine == "qwen":
        url = _env_url("ASR_QWEN_URL", "ws://host.docker.internal:6017")
    else:
        engine = "paraformer"
        url = _env_url("ASR_PARAFORMER_URL", "ws://host.docker.internal:6016")

    kwargs = {}
    if engine == "qwen":
        kwargs["seg_duration"] = QWEN_SEG_DURATION
        if (language or "").lower() in ("en", "en_us", "en_uk"):
            kwargs["language"] = "english"

    result = transcribe_file_sync(audio_path, url, encoding="s16le", **kwargs)
    segments = _tokens_to_segments(result.tokens, result.timestamps)
    return result.text, segments, f"capswriter:{engine}"


def transcribe_spk(audio_path):
    """调用 funasr_spk_server（带说话人分离）；返回 (text, segments, model_tag)。

    segments 额外携带 speaker 字段，并在文本前保留 [SpeakerN] 标记，
    供下游 LLM 校对时把说话人推断成真名。
    """
    url = _env_url("ASR_SPK_URL", "ws://host.docker.internal:8767")
    result = asyncio.run(_spk_session(audio_path, url))
    raw_segments = result.get("segments") or []
    segments = []
    parts = []
    for seg in raw_segments:
        speaker = seg.get("speaker") or "Speaker?"
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        segments.append({
            "start": seg.get("start_time"),
            "end": seg.get("end_time"),
            "text": f"[{speaker}] {text}",
            "speaker": speaker,
        })
        parts.append(f"[{speaker}] {text}")
    speakers = sorted({s["speaker"] for s in segments})
    return "\n".join(parts), segments, "funasr_spk:" + ("+".join(speakers) or "unknown")


def _ddg_search_snippets(query, limit=4):
    """DuckDuckGo HTML 端点免费搜索；失败返回空列表（兜底路径，不抛异常）。"""
    import html as html_module
    import re
    import httpx

    try:
        response = httpx.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"},
            timeout=15,
            trust_env=False,
        )
        titles = re.findall(r"result__a[^>]*>(.*?)</a>", response.text, re.S)
        snippets = re.findall(r"result__snippet[^>]*>(.*?)</a>", response.text, re.S)
        clean = lambda value: html_module.unescape(re.sub(r"<[^>]+>", "", value)).strip()
        return [
            f"{clean(t)}：{clean(s)}"
            for t, s in list(zip(titles, snippets))[:limit]
        ]
    except Exception:
        return []


def _speaker_resolution_config():
    """读取说话人解析设置；数据库不可用时用默认值。"""
    try:
        from app import get_db
        from ..models.setting import SettingModel

        db = get_db()
        if db is not None:
            return SettingModel(db).get_speaker_resolution()
    except Exception:
        pass
    from ..models.setting import SettingModel

    return dict(SettingModel.SPEAKER_RESOLUTION_DEFAULT)


def _tavily_search_snippets(query, limit=4):
    """Tavily 搜索（设置里配了可用 key 才走）；失败返回空列表。"""
    try:
        from app import get_db
        from ..models.setting import SettingModel

        db = get_db()
        config = SettingModel(db).get_tavily_config() if db is not None else {}
        keys = [key for key in (config or {}).get("api_keys") or [] if key]
        if not (config or {}).get("enabled") or not keys:
            return []
        from .web_search import search_web
        results = search_web(query, config, limit=limit)
        return [
            f"{item.get('title', '')}：{item.get('content', '')}"
            for item in results[:limit]
        ]
    except Exception:
        return []


def resolve_speakers(episode, transcript_text):
    """把 [SpeakerN] 解析成真名：LLM 结合节目元数据推断，置信度不足时搜索兜底。

    返回 {"speakers": {label: {"name","role","confidence"}}, "source": "llm"|"llm+search"|"failed"}。
    """
    import json as json_module

    from .llm_client import get_llm_client

    title = episode.get("title", "")
    summary = (episode.get("summary") or episode.get("content") or episode.get("description") or "")[:1200]
    feed = episode.get("feed_title") or ""
    if not feed and episode.get("feed_id"):
        try:
            from app import get_db

            db = get_db()
            if db is not None:
                feed_doc = db.feeds.find_one({"_id": episode["feed_id"]}, {"title": 1})
                feed = (feed_doc or {}).get("title", "")
        except Exception:
            pass
    excerpt = transcript_text[:2400]

    schema_hint = (
        '{"speakers": {"<SpeakerN>": {"name": "真名或null", "role": "身份", '
        '"confidence": 0.0, "evidence": "依据"}}}, "uncertain": true/false}'
    )
    base_prompt = (
        "以下是播客单集的说话人分离转录稿开头，[SpeakerN] 标签来自声纹聚类，编号与真人未知。"
        f"节目：{feed}；单集标题：{title}；简介：{summary}\n\n转录稿：\n{excerpt}\n\n"
        f"请结合节目常识与转录内容推断每个 Speaker 的真名与身份。ASR 可能有错字，"
        f"英文名按音译+原文给出。**只有在简介或转录稿里明确出现该人的姓名/称呼证据时才填 name，"
        f"否则 name 置 null 并给低置信度**——宁可保留 SpeakerN，也不要猜错人名。只输出JSON：{schema_hint}"
    )

    def call_llm(prompt):
        client = get_llm_client(task="transcript_normalize")
        result = client.chat(
            messages=[{"role": "user", "content": prompt}],
            json_mode=True,
        )
        data = json_module.loads(result["content"])
        return data.get("speakers") if isinstance(data, dict) else None

    config = _speaker_resolution_config()
    speakers = None
    source = "llm"
    try:
        speakers = call_llm(base_prompt)
    except Exception as error:
        return {"speakers": None, "source": "failed", "error": str(error)}

    def min_confidence(payload):
        if not payload:
            return 0.0
        values = []
        for item in payload.values():
            try:
                values.append(float((item or {}).get("confidence", 0)))
            except (TypeError, ValueError):
                values.append(0.0)
        return min(values) if values else 0.0

    if (
        config.get("search_fallback")
        and min_confidence(speakers) < float(config.get("confidence_threshold", 0.7))
    ):
        query = f"{feed} {title}".strip()
        snippets = _tavily_search_snippets(query)
        search_via = "llm+tavily"
        if not snippets:
            snippets = _ddg_search_snippets(query)
            search_via = "llm+search"
        if snippets:
            source = search_via
            search_prompt = (
                base_prompt
                + "\n\n以下是网络搜索到的本集相关摘录（可能含嘉宾名单）：\n"
                + "\n".join(snippets)
                + "\n\n请结合搜索结果重新推断。只输出同结构JSON。"
            )
            try:
                retry = call_llm(search_prompt)
                if min_confidence(retry) > min_confidence(speakers):
                    speakers = retry
            except Exception:
                pass

    return {"speakers": speakers, "source": source}


def apply_speaker_names(text, segments, resolution):
    """把解析出的真名应用到转录文本与 segments（[SpeakerN] → [真名]）。

    只应用置信度达到阈值的人名；低于阈值保留 SpeakerN，避免把猜错的真名写进正文。
    """
    speakers = (resolution or {}).get("speakers") or {}
    try:
        threshold = float(_speaker_resolution_config().get("confidence_threshold", 0.7))
    except (TypeError, ValueError):
        threshold = 0.7
    mapping = {}
    for label, info in speakers.items():
        info = info or {}
        name = info.get("name")
        try:
            confidence = float(info.get("confidence", 0))
        except (TypeError, ValueError):
            confidence = 0.0
        if name and name != "null" and confidence >= threshold:
            mapping[label] = str(name).strip()
    if not mapping:
        return text, segments
    for label, name in mapping.items():
        text = text.replace(f"[{label}]", f"[{name}]")
    for seg in segments:
        speaker = seg.get("speaker")
        if speaker in mapping:
            seg["text"] = seg["text"].replace(f"[{speaker}]", f"[{mapping[speaker]}]")
            seg["speaker"] = mapping[speaker]
    return text, segments


async def _spk_session(audio_path, url):
    import websockets

    with open(audio_path, "rb") as handle:
        data = handle.read()

    request = {
        "type": "upload_request",
        "data": {
            "file_name": os.path.basename(audio_path),
            "file_size": len(data),
            "file_hash": hashlib.md5(data).hexdigest(),
            "force_refresh": False,
            "output_format": "json",
        },
    }

    async with websockets.connect(url, max_size=128 * 1024 * 1024, open_timeout=30) as ws:
        await ws.send(json.dumps(request))
        while True:
            message = json.loads(await ws.recv())
            mtype = message.get("type")
            payload = message.get("data") or {}
            if mtype == "error":
                raise RuntimeError(f"spk 服务错误: {payload.get('message') or payload}")
            if mtype == "task_complete":
                return payload.get("result") or {}
            if mtype == "upload_ready":
                await ws.send(json.dumps({
                    "type": "upload_data",
                    "data": {
                        "task_id": payload.get("task_id"),
                        "file_data": base64.b64encode(data).decode("ascii"),
                    },
                }))
            # progress / task_queued / upload_complete 等中间消息直接忽略
