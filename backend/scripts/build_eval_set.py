#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从当前库生成一份"可判分的固定评测集"：按最近有文稿的单集生成问题。

每个问题期望命中的 episode_id 就是该集本身，便于准确计算 Recall@10。
用法：cd backend && uv run python scripts/build_eval_set.py
输出：docs/ai/eval-set-grounded.json
"""
import json
import os
from datetime import datetime

import pymongo

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.getenv("EVAL_OUT", os.path.join(ROOT, "docs", "ai", "eval-set-grounded.json"))


def main():
    db = pymongo.MongoClient(os.getenv("MONGO_URI", "mongodb://mongo:27017"))[os.getenv("MONGO_DB", "podcast")]
    episodes = []
    for episode in db.episodes.find({"has_transcript": True}, {"title": 1, "published": 1, "feed_id": 1}).sort("published", -1):
        transcript = db.transcripts.find_one({"episode_id": episode["_id"]}, {"text": 1})
        if not transcript or len(transcript.get("text") or "") < 500:
            continue
        episodes.append(episode)
        if len(episodes) >= 20:
            break
    feeds = {feed["_id"]: feed.get("title", "") for feed in db.feeds.find({}, {"title": 1})}
    cases = []
    for index, episode in enumerate(episodes, 1):
        title = (episode.get("title") or "").strip()
        published = episode.get("published")
        cases.append({
            "id": f"g{index:02d}",
            "type": "lookup",
            "question": f"《{title}》这期主要讲了什么？",
            "keywords": [],
            "expected_episode_ids": [str(episode["_id"])],
            "expected_titles": [title],
            "feed": feeds.get(episode.get("feed_id"), ""),
            "published": published.strftime("%Y-%m-%d") if hasattr(published, "strftime") else "",
        })
    # 无答案题，验证不会硬编
    cases.extend([
        {"id": "n01", "type": "no_answer", "question": "火星上的恐龙怎么买保险？", "keywords": []},
        {"id": "n02", "type": "no_answer", "question": "2025年诺贝尔文学奖得主是谁？", "keywords": []},
    ])
    with open(OUT, "w", encoding="utf-8") as handle:
        json.dump(cases, handle, ensure_ascii=False, indent=2)
    print(f"wrote {OUT} ({len(cases)} cases)")


if __name__ == "__main__":
    main()
