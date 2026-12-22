#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""固定评测集跑 AI 问答：调用 /api/search/ask，输出核心指标。

用法：
  cd backend
  PODMASTER_TOKEN='...' uv run python scripts/eval_qa.py
可选：
  PODMASTER_BASE_URL=http://127.0.0.1:5000/api
  EVAL_SET=/path/to/eval-set.json
  EVAL_OUT=docs/ai/eval-results.json
"""
import json
import os
import statistics
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
BASE_URL = os.getenv("PODMASTER_BASE_URL", "http://127.0.0.1:5000/api").rstrip("/")
TOKEN = os.getenv("PODMASTER_TOKEN", "")
EVAL_SET = Path(os.getenv("EVAL_SET", str(ROOT / "docs/ai/eval-set.json")))
EVAL_OUT = Path(os.getenv("EVAL_OUT", str(ROOT / "docs/ai/eval-results.json")))


def ask(question):
    response = requests.post(
        f"{BASE_URL}/search/ask",
        json={"question": question, "limit": 12},
        headers={"Authorization": f"Bearer {TOKEN}"} if TOKEN else {},
        timeout=600,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("success"):
        raise RuntimeError(payload.get("message") or "ask failed")
    return payload["data"]


def main():
    if not TOKEN:
        print("缺少 PODMASTER_TOKEN", file=sys.stderr)
        return 2
    cases = json.loads(EVAL_SET.read_text(encoding="utf-8"))
    limit = int(os.getenv("EVAL_LIMIT", "0") or 0)
    if limit > 0:
        cases = cases[:limit]
    results = []
    latencies = []
    for case in cases:
        started = time.time()
        try:
            data = ask(case["question"])
            elapsed = round(time.time() - started, 1)
            answer = data.get("answer") or ""
            citations = data.get("citations") or []
            claims = data.get("claims") or []
            verified = [claim for claim in claims if claim.get("citation_verified")]
            keyword_pass = all(str(keyword).lower() in answer.lower() for keyword in case.get("keywords") or [])
            expected_episode_ids = set(case.get("expected_episode_ids") or [])
            recall_hit = None
            if expected_episode_ids:
                recall_hit = any(str(citation.get("episode_id")) in expected_episode_ids for citation in citations)
            insufficient_pass = (
                bool(data.get("insufficient"))
                or any(marker in answer for marker in ("没有足够信息", "没有检索到", "无法回答", "没有相关信息"))
            )
            ok = insufficient_pass if case.get("type") == "no_answer" else bool(answer.strip()) and keyword_pass
            if recall_hit is not None:
                ok = ok and recall_hit
            row = {
                "id": case["id"], "type": case.get("type"), "question": case["question"],
                "ok": ok, "keyword_pass": keyword_pass, "recall_hit": recall_hit,
                "insufficient": bool(data.get("insufficient")),
                "answer": answer[:500], "citations": len(citations), "claims": len(claims),
                "claims_verified": len(verified), "latency_seconds": elapsed,
            }
        except Exception as error:
            elapsed = round(time.time() - started, 1)
            row = {"id": case["id"], "type": case.get("type"), "question": case["question"],
                   "ok": False, "error": str(error)[:300], "latency_seconds": elapsed}
        results.append(row)
        latencies.append(row["latency_seconds"])
        mark = "PASS" if row.get("ok") else "FAIL"
        print(f"[{mark}] {row['id']} {row['question'][:40]} · {row['latency_seconds']}s")

    normal = [row for row in results if row.get("type") != "no_answer"]
    no_answer = [row for row in results if row.get("type") == "no_answer"]
    recall_rows = [row for row in results if row.get("recall_hit") is not None]
    all_claims = sum(row.get("claims", 0) for row in normal)
    verified_claims = sum(row.get("claims_verified", 0) for row in normal)
    summary = {
        "total": len(results),
        "passed": sum(1 for row in results if row.get("ok")),
        "pass_rate": round(sum(1 for row in results if row.get("ok")) / max(1, len(results)), 3),
        "normal_pass_rate": round(sum(1 for row in normal if row.get("ok")) / max(1, len(normal)), 3),
        "no_answer_pass_rate": round(sum(1 for row in no_answer if row.get("ok")) / max(1, len(no_answer)), 3) if no_answer else None,
        "recall_at_10": round(sum(1 for row in recall_rows if row.get("recall_hit")) / max(1, len(recall_rows)), 3) if recall_rows else None,
        "citation_support_rate": round(verified_claims / max(1, all_claims), 3) if all_claims else None,
        "avg_citations": round(statistics.mean([row.get("citations", 0) for row in normal]) if normal else 0, 1),
        "avg_latency_seconds": round(statistics.mean(latencies) if latencies else 0, 1),
        "p95_latency_seconds": round(sorted(latencies)[max(0, int(len(latencies) * 0.95) - 1)] if latencies else 0, 1),
    }
    EVAL_OUT.write_text(json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"saved -> {EVAL_OUT}")
    return 0 if summary["pass_rate"] >= 0.8 else 1


if __name__ == "__main__":
    raise SystemExit(main())
