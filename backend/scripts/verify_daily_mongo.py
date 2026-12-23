"""Exercise the real scheduler against a disposable loopback-only mongod, without a live URI."""
import socket
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from pymongo import MongoClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import ensure_indexes
from app.services import daily_report_service as daily
from app.services.daily_digest import DailyDigest

NOW = datetime(2026, 12, 3, 0, 6, tzinfo=daily.HONG_KONG)
DAY = "2026-12-02"


def verify(db):
    db.daily_notes.create_index("key", unique=True)
    ensure_indexes(db)
    ensure_indexes(db)
    assert db.daily_notes.index_information()["key_1"]["unique"]
    transcript_id = db.transcripts.insert_one({"episode_id": "indexed", "text": "test"}).inserted_id
    plan = db.transcripts.find({"episode_id": "indexed"}).explain()["queryPlanner"]["winningPlan"]
    assert "episode_id_1__id_-1" in str(plan)
    db.transcripts.delete_one({"_id": transcript_id})
    feed = db.feeds.insert_one({"title": "Synthetic", "rss_url": "https://example.org/feed"}).inserted_id
    for n, published in enumerate([datetime(2026, 12, 1, 16), datetime(2026, 12, 2, 16),
                                    "2026-12-02T23:59:00+08:00", datetime(2026, 12, 1, 15)]):
        db.episodes.insert_one({"guid": str(n), "title": f"Sample {n}", "feed_id": feed,
                                "published": published, "summary": "A synthetic finding."})
    service = daily.DailyReportService(db)
    _, materials = service.collect(DAY)
    assert [m["title"] for m in materials] == ["Sample 2", "Sample 0"]
    # Simultaneous startups, and stale workers resuming after a newer write.
    rolling = DailyDigest(db)
    live = rolling.live(NOW - timedelta(hours=1))
    assert [i["title"] for i in live["items"]] == ["Sample 0"]
    assert not db.daily_digests.count_documents({})
    with ThreadPoolExecutor(max_workers=6) as executor:
        list(executor.map(rolling.archive_recent, [NOW] * 6))
    assert db.daily_digests.count_documents({"_id": DAY}) == 1
    assert [i["title"] for i in rolling.read(DAY, NOW)["digest"]["items"]] == ["Sample 2", "Sample 0"]
    assert rolling.read(now=NOW)["date"] == DAY
    for first_write in (False, True):
        if first_write:
            db.daily_digests.delete_one({"_id": DAY})
        stale = rolling._cards(DAY)
        stale["items"][0]["title"] = "stale"
        def out_of_order(day):
            db.episodes.update_one({"guid": "2"}, {"$set": {"title": "newer"}})
            DailyDigest(db)._save_snapshot(day, NOW + timedelta(minutes=1))
            return stale
        with patch.object(rolling, "_cards", side_effect=out_of_order):
            rolling._save_snapshot(DAY, NOW)
        assert rolling.read(DAY, NOW)["digest"]["items"][0]["title"] == "newer"
        db.episodes.update_one({"guid": "2"}, {"$set": {"title": "Sample 2"}})
    rolling.archive_recent(NOW)
    assert db.daily_reports.count_documents({}) == db.daily_report_runs.count_documents({}) == 0
    source = materials[0]["episode_id"]
    def respond(prompt):
        if "发现日报" in prompt:
            return {"items": [{"episode_id": source, "title": "Result", "evidence": "A synthetic finding."}]}
        return {"findings": [{"claim": "Result", "evidence": "A synthetic finding."}]}
    gate = Barrier(8)
    def attempt(_):
        gate.wait(timeout=10)
        return daily.generate_previous_day(db, NOW)
    with patch.object(daily.DailyReportService, "_chat_json", side_effect=respond) as calls:
        with ThreadPoolExecutor(max_workers=8) as executor:
            assert sum(bool(x) for x in executor.map(attempt, range(8))) == 1
        assert calls.call_count == 3
        assert db.daily_reports.count_documents({}) == 1 and service.read()["date"] == DAY
        assert len([entry for entry in rolling.archive() if entry["date"] == DAY]) == 1
        assert rolling.read(DAY, NOW)["delivery"] == {"state": "ready"}
        assert db.daily_notes.count_documents({}) == 2
        assert not daily.generate_previous_day(db, NOW + timedelta(hours=1))
    with daily._publication_slot(db, DAY) as old:
        db.daily_report_runs.update_one(old, {"$set": {"lease_until": datetime(2000, 1, 1)}})
        with daily._publication_slot(db, DAY) as current:
            try:
                service._publish({"date": DAY}, old)
            except daily.ReportBusy:
                pass
            else:
                raise AssertionError("Expired lease was allowed to publish")
            assert db.daily_report_runs.find_one(current)
    print("MongoDB integration passed: indexes, dates, stale writers, eight contenders, one issue, lease recovery.")


def main(executable):
    with tempfile.TemporaryDirectory(prefix="podmaster-check-") as folder:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = subprocess.Popen([executable, "--bind_ip", "127.0.0.1", "--port", str(port),
                                   "--dbpath", folder, "--nounixsocket", "--wiredTigerCacheSizeGB", "0.25"],
                                  stdout=subprocess.DEVNULL)
        try:
            with MongoClient("127.0.0.1", port, serverSelectionTimeoutMS=12000) as client:
                if client.admin.command("serverStatus")["pid"] != server.pid:
                    raise RuntimeError("The server is not our disposable process")
                verify(client.daily_scheduler_fixture)
        finally:
            server.terminate()
            server.wait(timeout=25)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "mongod")
