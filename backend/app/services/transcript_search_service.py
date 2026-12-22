# -*- coding: utf-8 -*-
"""播客文稿 RAG 问答：查询规划 → 混合检索 → 上下文组装 → 带出处回答。

这一层负责：
- Query Planner：意图、时间范围（昨天/过去一周/上个月…）、比较类拆子查询；
- 多路召回 + 合并去重 + 每集多样性配额；
- 上下文预算控制（≤12k 字，优先保证多来源）；
- 结构化回答（answer/claims/citations/insufficient）+ 引用核验；
- 多轮对话历史与流式输出。
"""
import json
import re
from datetime import datetime, timedelta, timezone

from .transcript_chunk_service import TranscriptChunkService, query_terms

HONG_KONG = timezone(timedelta(hours=8))
MAX_CONTEXT_CHARS = 12000
MAX_HISTORY_MESSAGES = 8
PER_DOC_LIMIT = 3


def parse_time_range(question, now=None):
    """把中文时间表达转成 ISO 日期范围；解析不了返回 None。"""
    text = re.sub(r"\s+", "", question or "")
    now = now or datetime.now(HONG_KONG)
    today = now.date()

    def rng(start, end=None):
        return {"from": start.isoformat(), "to": (end or start).isoformat()}

    explicit = re.search(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", text)
    if explicit:
        try:
            return rng(datetime(*map(int, explicit.groups())).date())
        except ValueError:
            return None
    english = (question or "").lower()
    if "昨天" in text or re.search(r"\byesterday\b", english):
        return rng(today - timedelta(days=1))
    if "今天" in text or re.search(r"\btoday\b", english):
        return rng(today)
    if "前天" in text:
        return rng(today - timedelta(days=2))
    if any(word in text for word in ("过去一周", "最近一周", "近一周", "过去7天", "最近7天", "近7天")) or re.search(r"\b(?:past|last) (?:seven|7) days\b|\bpast week\b", english):
        return rng(today - timedelta(days=6), today)
    if any(word in text for word in ("过去一个月", "最近一个月", "近一个月", "过去30天", "最近30天")) or re.search(r"\bpast month\b", english):
        return rng(today - timedelta(days=29), today)
    if "上周" in text or re.search(r"\blast week\b", english):
        start = today - timedelta(days=today.weekday() + 7)
        return rng(start, start + timedelta(days=6))
    if "本周" in text or "这周" in text or re.search(r"\bthis week\b", english):
        return rng(today - timedelta(days=today.weekday()), today)
    if "上个月" in text or "上月" in text or re.search(r"\blast month\b", english):
        first = today.replace(day=1)
        last_month_end = first - timedelta(days=1)
        return rng(last_month_end.replace(day=1), last_month_end)
    if "本月" in text or "这个月" in text or re.search(r"\bthis month\b", english):
        return rng(today.replace(day=1), today)
    match = re.search(r"(?:过去|最近|近)(\d{1,3})天", text)
    if match:
        days = max(1, int(match.group(1)))
        return rng(today - timedelta(days=days - 1), today)
    return None


def detect_intent(question):
    text = (question or "").lower()
    if any(word in text for word in ("对比", "比较", "区别", "差异", " vs ", "vs.", " versus ")):
        return "compare"
    if any(word in text for word in ("趋势", "变化", "演进", "发展", "最近", "过去")):
        return "trend"
    if any(word in text for word in ("主要观点", "总结", "汇总", "梳理", "有哪些", "讲了什么", "说了什么")):
        return "digest"
    if any(word in text for word in ("推荐", "值得听", "哪期", "哪一集")):
        return "recommend"
    return "lookup"


FOLLOWUP = re.compile(
    r"(?:这个|这位|这期|这一点|以上|上述|刚才|前面|他的|她的|它的|他们|具体呢|为什么呢|然后呢|那后来)"
    r"|^(?:why[?.! ]?$|what about|tell me more|elaborate|how so|and (?:then|why))|\b(?:that|this) (?:point|claim|episode|guest|argument)\b",
    flags=re.I,
)


class TranscriptSearchService:
    def __init__(self, db, owner_id=None):
        self.db = db
        self.chunks = TranscriptChunkService(db, owner_id=owner_id)

    # ---- 查询规划 ----
    def plan(self, question, history=None):
        plan = {"intent": detect_intent(question), "time_range": parse_time_range(question), "subqueries": []}
        if plan["intent"] == "compare":
            parts = [part.strip() for part in re.split(r"(?:对比|比较|和|与|vs\.?|versus)", question or "", flags=re.I) if part.strip()]
            if len(parts) >= 2:
                plan["subqueries"] = parts[:3]
        # Only carry context when the wording actually refers to a previous turn.
        if FOLLOWUP.search(question or ""):
            prior = [item["content"].strip() for item in (history or [])[-MAX_HISTORY_MESSAGES:]
                     if isinstance(item, dict) and item.get("role") == "user" and isinstance(item.get("content"), str) and item["content"].strip()]
            if prior:
                topic = next((item for item in reversed(prior) if not FOLLOWUP.search(item)), prior[-1])
                plan["context_query"] = topic[-500:]
                if not plan["time_range"]:
                    plan["time_range"] = parse_time_range(topic)
        return plan

    def _search_once(self, query, limit, episode_id, doc_type, plan, title_contains=None, issue=None):
        time_range = plan.get("time_range") or {}
        return self.chunks.search(
            query,
            limit=limit,
            episode_id=episode_id,
            doc_type=doc_type,
            published_from=time_range.get("from"),
            published_to=time_range.get("to"),
            title_contains=title_contains,
            **({"issue": issue} if issue else {}),
        )

    # ---- 检索 ----
    def search(self, query, limit=20, episode_id=None, doc_type=None):
        plan = self.plan(query)
        return self._search_once(query, limit, episode_id, doc_type, plan)

    def _expanded_terms(self, question, bilingual=False):
        """让模型抽出检索关键词；bilingual 时输出中英双语（跨语言检索用）。"""
        try:
            from .llm_client import get_llm_client

            instruction = (
                "从下面这个问题里抽出用于全文检索的关键词（人名/公司/技术/主题），"
                "只输出用空格分隔的关键词，不要解释"
            )
            if bilingual:
                instruction += "。关键词必须同时给出中文和英文写法（如 英伟达 NVIDIA）"
            client = get_llm_client(task="briefing")
            result = client.chat(messages=[{"role": "user", "content": (
                f"{instruction}：\n{question}"
            )}], json_mode=False)
            return (result or {}).get("content", "").strip()
        except Exception:
            return ""

    @staticmethod
    def _char_ngrams(text, n=2):
        compact = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (text or "").lower())
        if len(compact) < n:
            return set()
        return {compact[index:index + n] for index in range(len(compact) - n + 1)}

    def _rerank_hybrid(self, rows, question):
        """BM25 + 字符 n-gram 相似度（轻量混合召回，不引入外部 embedding）。"""
        query_grams = self._char_ngrams(question, 2)
        if not query_grams:
            return rows
        for row in rows:
            grams = self._char_ngrams(row.get("text") or row.get("snippet") or "", 2)
            overlap = len(query_grams & grams) / max(1, len(query_grams))
            row["bm25_score"] = row.get("score", 0)
            row["lexical_similarity"] = round(overlap, 3)
            row["score"] = round(row.get("score", 0) + 8 * overlap, 4)
        rows.sort(key=lambda row: row["score"], reverse=True)
        return rows

    def _diversify(self, rows, limit):
        """同一期节目最多 PER_DOC_LIMIT 个 chunk，并优先让不同节目进入前几名。"""
        rows = sorted(rows, key=lambda row: row["score"], reverse=True)
        groups = {}
        for row in rows:
            key = row.get("episode_id") or row.get("doc_id") or row.get("chunk_id")
            groups.setdefault(key, []).append(row)
        picked, picked_ids = [], set()
        # 第一轮每个文档取一条，保证来源多样性
        for key, group in groups.items():
            if len(picked) >= limit:
                break
            row = group[0]
            picked.append(row)
            picked_ids.add(row["chunk_id"])
        # 第二轮按分数补足，每文档最多 PER_DOC_LIMIT
        for row in rows:
            if len(picked) >= limit:
                break
            if row["chunk_id"] in picked_ids:
                continue
            key = row.get("episode_id") or row.get("doc_id")
            if sum(1 for item in picked if (item.get("episode_id") or item.get("doc_id")) == key) >= PER_DOC_LIMIT:
                continue
            picked.append(row)
            picked_ids.add(row["chunk_id"])
        picked.sort(key=lambda row: row["score"], reverse=True)
        return picked

    def retrieve(self, question, limit=12, episode_id=None, doc_type=None, history=None, issue=None):
        plan = self.plan(question, history)
        topic = plan.get("context_query")
        subject = f"{question} {topic}" if topic else question
        query_list = [subject] + (plan.get("subqueries") or [])
        broad_issue_query = issue and re.search(r"要点|总结|最重要|讲了什么|key point|summari[sz]e|main takeaway", question, re.I)
        if broad_issue_query:
            rows = self.chunks.scoped_passages(limit, episode_id, doc_type, issue)
            self._attach_published(rows)
            return rows
        merged = {}
        # 用户用《标题》明确指向单集时，先按标题精确召回，保证"这期讲了什么"不会答成别的节目
        title_match = re.search(r"《([^》]{2,160})》", subject or "")
        if title_match and not episode_id:
            for row in self._search_once(title_match.group(1), limit * 2, episode_id, doc_type, plan,
                                         title_contains=title_match.group(1), issue=issue):
                row["score"] += 100
                merged[row["chunk_id"]] = row
        for query in query_list:
            for row in self._search_once(query, limit * 2, episode_id, doc_type, plan, issue=issue):
                merged.setdefault(row["chunk_id"], row)
                merged[row["chunk_id"]]["score"] = max(merged[row["chunk_id"]]["score"], row["score"])
        results = list(merged.values())
        if len(results) < 3 or re.search(r"[\u4e00-\u9fff]", question or ""):
            expanded = self._expanded_terms(subject, bilingual=bool(re.search(r"[\u4e00-\u9fff]", question or "")))
            if expanded:
                for row in self._search_once(expanded, limit * 2, episode_id, doc_type, plan, issue=issue):
                    if row["chunk_id"] not in merged:
                        merged[row["chunk_id"]] = row
                        results.append(row)
        results = self._rerank_hybrid(list(merged.values()), subject)
        results = self._diversify(results, limit)
        if not results and (episode_id or issue):
            results = self.chunks.scoped_passages(limit, episode_id, doc_type, issue)
        self._attach_published(results)
        return results

    def _attach_published(self, rows):
        """给检索结果补上剧集发布日期：问答需要它回答"最近/什么时候"类问题。"""
        episode_ids = {row.get("episode_id") for row in rows if row.get("episode_id")}
        report_ids = {row["doc_id"] for row in rows if row.get("doc_type") == "briefing" and row.get("doc_id")}
        if report_ids:
            periods = {
                report["report_id"]: report.get("period", {})
                for report in self.db.briefing_reports.find({"report_id": {"$in": list(report_ids)}}, {"period": 1, "report_id": 1})
            }
            for row in rows:
                if row.get("doc_type") == "briefing":
                    period = periods.get(row.get("doc_id")) or {}
                    row["period_type"] = period.get("type")
                    row["period_start"] = period.get("start")
                    row["doc_mode"] = row.get("doc_mode") or None
        if not episode_ids:
            return
        from bson import ObjectId

        wanted = []
        for value in episode_ids:
            try:
                wanted.append(ObjectId(value))
            except Exception:
                continue
        published = {
            str(doc["_id"]): doc.get("published")
            for doc in self.db.episodes.find({"_id": {"$in": wanted}}, {"published": 1})
        }
        for row in rows:
            date = published.get(row.get("episode_id"))
            if date:
                row["published"] = date.strftime("%Y-%m-%d") if hasattr(date, "strftime") else str(date)[:10]

    # ---- 上下文 ----
    def build_context(self, passages, max_chars=MAX_CONTEXT_CHARS):
        citations, blocks = [], []
        used = 0
        for passage in passages:
            text = passage.get("text") or passage.get("snippet") or ""
            if not text.strip():
                continue
            if used + len(text) > max_chars and blocks:
                continue
            if len(text) > max_chars:
                text = text[:max_chars]
            used += len(text)
            index = len(citations) + 1
            stamp = ""
            if passage.get("start") is not None:
                seconds = int(passage["start"])
                stamp = f" @{seconds // 60:02d}:{seconds % 60:02d}"
            date = f" {passage['published']}" if passage.get("published") else ""
            blocks.append(f"[{index}] 《{passage.get('title','')}》（{passage.get('feed','')}{date}）{stamp}\n{text}")
            citations.append({
                "index": index,
                "chunk_id": passage.get("chunk_id"),
                "episode_id": passage.get("episode_id"),
                "doc_type": passage.get("doc_type") or "episode",
                "doc_id": passage.get("doc_id"),
                "period_type": passage.get("period_type"),
                "period_start": passage.get("period_start"),
                "doc_mode": passage.get("doc_mode"),
                "title": passage.get("title", ""),
                "feed": passage.get("feed", ""),
                "published": passage.get("published"),
                "start": passage.get("start"),
                "end": passage.get("end"),
                "snippet": passage.get("snippet", ""),
            })
        return "\n\n".join(blocks), citations

    def _build_messages(self, question, passages, history, plan):
        context, citations = self.build_context(passages)
        time_text = ""
        if plan.get("time_range"):
            time_text = f"问题的时间范围：{plan['time_range']['from']} 至 {plan['time_range']['to']}。"
        system = (
            "你是用户私人播客资料库的问答助手。你的唯一事实来源是下面检索到的转录文稿片段。"
            "规则：1) 只依据片段回答，不得使用片段之外的知识；2) 跟随用户提问语言，直接、具体，结论放在开头；"
            "3) 引用具体内容时在句末标注 [编号]；4) 片段不足以回答时明确说“现有文稿里没有足够信息”，"
            "并说明缺什么；5) 不要编造人名、数字和结论。片段标注里有发布日期，"
            "引用编号只对应本轮片段，以前的回答只帮助理解提问，不能当作证据。"
            "涉及最近或什么时候的问题要利用日期排序作答。"
            "日刊和简报是编辑内容；若引用的是简报，请明确说是简报的归纳，不把它当成嘉宾逐字原话。"
            f"{time_text}\n\n检索到的片段：\n{context}"
        )
        messages = [{"role": "system", "content": system}]
        for item in (history or [])[-MAX_HISTORY_MESSAGES:]:
            role = item.get("role")
            content = (item.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": question})
        return messages, citations, context

    def _build_json_messages(self, question, passages, history, plan):
        context, citations = self.build_context(passages)
        time_text = f"时间范围：{plan['time_range']['from']} 至 {plan['time_range']['to']}。" if plan.get("time_range") else ""
        system = (
            "你是用户私人播客资料库的问答助手。只依据给定片段回答，不得使用片段外知识。"
            f"{time_text}\n"
            "输出严格 JSON：{\"answer\":\"中文答案\",\"claims\":[{\"text\":\"结论\",\"citation_ids\":[1],\"confidence\":\"high|medium|low\"}],"
            "\"insufficient\":false,\"missing\":[],\"followups\":[]}。"
            "每个事实性结论必须有 citation_ids；片段不足时 insufficient=true 并在 missing 写明缺什么。"
            f"\n\n片段：\n{context}"
        )
        messages = [{"role": "system", "content": system}]
        for item in (history or [])[-MAX_HISTORY_MESSAGES:]:
            if item.get("role") in ("user", "assistant") and item.get("content"):
                messages.append({"role": item["role"], "content": item["content"]})
        messages.append({"role": "user", "content": question})
        return messages, citations, context

    @staticmethod
    def _has_cjk(text):
        return bool(re.search(r"[\u4e00-\u9fff]", text or ""))

    def _verify_claims(self, payload, citations, passages):
        """校验 claim 的引用 id 是否存在，并做词面支持度估计（跨语言时跳过词面判断）。"""
        if not isinstance(payload, dict):
            return payload
        valid_ids = {citation["index"] for citation in citations}
        claims = []
        for claim in payload.get("claims") or []:
            if not isinstance(claim, dict):
                continue
            ids = [int(value) for value in (claim.get("citation_ids") or []) if str(value).isdigit()]
            ids = [value for value in ids if value in valid_ids]
            claim["citation_ids"] = ids
            cited_text = " ".join((passages[value - 1].get("text") or "") for value in ids if 0 < value <= len(passages))
            if not ids:
                claim["citation_verified"] = False
                claim["support_score"] = 0.0
            elif ids and self._has_cjk(claim.get("text", "")) != self._has_cjk(cited_text):
                # 中英跨语言：词面无法判断，保留引用 id 但标记为未做词面核验
                claim["citation_verified"] = True
                claim["support_score"] = None
            else:
                terms = query_terms(claim.get("text", ""))
                coverage = sum(1 for term in terms if term in cited_text.lower()) / max(1, len(terms))
                claim["support_score"] = round(coverage, 2)
                claim["citation_verified"] = coverage >= 0.2
            claims.append(claim)
        payload["claims"] = claims
        return payload

    # ---- 问答 ----
    def ask(self, question, limit=12, history=None, episode_id=None, doc_type=None, issue=None):
        plan = self.plan(question, history)
        if issue:
            plan["time_range"] = None
        passages = self.retrieve(question, limit=limit, episode_id=episode_id, doc_type=doc_type, history=history, issue=issue)
        if not passages:
            if plan.get("time_range"):
                window = f"{plan['time_range']['from']} 至 {plan['time_range']['to']}"
                answer = f"{window} 没有可用的转录文稿（例如这段时间没有新节目，或节目尚未转写）。"
                missing = [f"{window} 内的节目文稿"]
            else:
                answer = "我在你的转录文稿里没有检索到相关内容。可以换个关键词，或先给相关节目做转写。"
                missing = ["相关主题的转录文稿"]
            return {
                "answer": answer,
                "citations": [], "claims": [], "insufficient": True,
                "missing": missing, "followups": [],
                "retrieval": {"hits": 0, "intent": plan["intent"], "time_range": plan["time_range"]},
            }
        messages, citations, context = self._build_json_messages(question, passages, history, plan)
        answer = None
        error = None
        payload = None
        try:
            from .llm_client import get_llm_client

            client = get_llm_client(task="briefing")
            result = client.chat(messages=messages, json_mode=True)
            raw = ((result or {}).get("content") or "").strip()
            raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                payload = {"answer": raw, "claims": [], "insufficient": False}
            payload = self._verify_claims(payload, citations, passages)
            answer = payload.get("answer") or ""
        except Exception:
            error = "MODEL_UNAVAILABLE"
        if not answer:
            lines = [f"模型暂时不可用，先给你检索到的 {len(citations)} 段原文："]
            for citation in citations:
                lines.append(f"[{citation['index']}] 《{citation['title']}》：{citation['snippet']}")
            answer = "\n".join(lines)
            payload = {"claims": [], "insufficient": False}
        return {
            "answer": answer,
            "citations": citations,
            "claims": payload.get("claims") or [],
            "insufficient": bool(payload.get("insufficient")),
            "missing": payload.get("missing") or [],
            "followups": payload.get("followups") or [],
            "retrieval": {"hits": len(passages), "context_chars": len(context), "intent": plan["intent"],
                          "time_range": plan["time_range"]},
            "error": error,
        }

    def ask_stream(self, question, limit=12, history=None, episode_id=None, doc_type=None, issue=None):
        """流式问答生成器：先 yield ("sources", citations)，再持续 yield ("delta", text)。"""
        plan = self.plan(question, history)
        if issue:
            plan["time_range"] = None
        passages = self.retrieve(question, limit=limit, episode_id=episode_id, doc_type=doc_type, history=history, issue=issue)
        if not passages:
            yield "sources", []
            yield "delta", "没有找到相关文稿。试试节目名称、嘉宾姓名或更具体的关键词。"
            return
        messages, citations, _context = self._build_messages(question, passages, history, plan)
        yield "sources", citations
        from .llm_client import get_llm_client

        client = get_llm_client(task="briefing")
        try:
            for text in client.chat_stream(messages=messages):
                yield "delta", text
        finally:
            client.close()
