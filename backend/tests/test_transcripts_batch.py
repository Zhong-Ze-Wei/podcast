"""批量补齐文稿：按 episode_ids 精确范围提交，以及状态轮询的计数口径。"""
from datetime import datetime

from bson import ObjectId

from app.api import transcripts as api
from tests.auth_helpers import add_user, auth_headers, make_auth_app


class DummyProcessing:
    """替身：记录提交而不真正起线程去调用本地 ASR。"""

    calls = []

    def __init__(self, db, queue):
        self.db = db

    def active_task_id(self, episode_id, task_type, dedup_key):
        return None

    def submit(self, episode, task_type, dedup_key, func, owner_id, on_failure=None):
        DummyProcessing.calls.append({"episode_id": str(episode["_id"]), "dedup_key": dedup_key})
        return f"task-{episode['_id']}"


def make_client(db):
    app = make_auth_app((api.transcripts_bp, "/api/transcripts"))
    app.db = db
    user = add_user(db, "batch@example.com")
    return app.test_client(), auth_headers(user)


def add_episode(db, **fields):
    doc = {"title": "ep", "status": "new", "published": datetime(2026, 10, 1), **fields}
    db.episodes.insert_one(doc)
    return doc


def test_batch_scoped_to_episode_ids_submits_only_downloadable_missing(monkeypatch):
    DummyProcessing.calls = []
    from tests.conftest import MockDB

    db = MockDB()
    http, headers = make_client(db)
    monkeypatch.setattr(api, "EpisodeProcessingService", DummyProcessing)

    done = add_episode(db, guid="youtube:done", audio_url="https://a/done.mp3", has_transcript=True)
    db.transcripts.insert_one({"episode_id": done["_id"], "text": "已有"})
    ready = add_episode(db, guid="youtube:ready", audio_url="https://a/ready.mp3")
    no_audio = add_episode(db, guid="local-only")  # 无可取音频
    downloadable = add_episode(db, guid="youtube:dl")
    missing_id = str(ObjectId())

    response = http.post(
        "/api/transcripts/batch",
        json={
            "provider": "local_paraformer",
            "episode_ids": [
                str(done["_id"]),
                str(ready["_id"]),
                str(no_audio["_id"]),
                str(downloadable["_id"]),
                "not-an-object-id",
                missing_id,
            ],
        },
        headers=headers,
    )

    assert response.status_code == 200
    data = response.get_json()["data"]
    assert data["submitted"] == 2
    assert set(data["episode_ids"]) == {str(ready["_id"]), str(downloadable["_id"])}
    assert data["skipped_done"] == 1
    assert data["skipped_unavailable"] == 1
    assert data["skipped_missing"] == 2
    assert len(data["task_ids"]) == 2
    assert {call["episode_id"] for call in DummyProcessing.calls} == {str(ready["_id"]), str(downloadable["_id"])}


def test_batch_skips_episode_that_is_already_processing(monkeypatch):
    DummyProcessing.calls = []
    from tests.conftest import MockDB

    db = MockDB()
    http, headers = make_client(db)
    monkeypatch.setattr(api, "EpisodeProcessingService", DummyProcessing)

    busy = add_episode(db, guid="youtube:busy", audio_url="https://a/busy.mp3", status="transcribing")
    response = http.post(
        "/api/transcripts/batch",
        json={"episode_ids": [str(busy["_id"])]},
        headers=headers,
    )
    data = response.get_json()["data"]
    assert data["submitted"] == 0
    assert data["skipped_busy"] == 1
    assert DummyProcessing.calls == []


def test_batch_status_reports_coverage_and_aggregate():
    from tests.conftest import MockDB

    db = MockDB()
    http, headers = make_client(db)

    done = add_episode(db, guid="youtube:done")
    db.transcripts.insert_one({"episode_id": done["_id"], "text": "已有"})
    working = add_episode(db, guid="youtube:working", status="transcribing")
    failed = add_episode(db, guid="youtube:failed")
    db.tasks.insert_one({"episode_id": str(working["_id"]), "task_type": "transcribe",
                         "status": "processing", "progress": 40, "created_at": datetime(2026, 10, 1, 9)})
    db.tasks.insert_one({"episode_id": str(failed["_id"]), "task_type": "transcribe",
                         "status": "failed", "progress": 12, "error_message": "no audio", "created_at": datetime(2026, 10, 1, 9)})

    response = http.get(
        "/api/transcripts/batch/status",
        query_string={"episode_ids": f"{done['_id']},{working['_id']},{failed['_id']}"},
        headers=headers,
    )

    assert response.status_code == 200
    payload = response.get_json()["data"]
    assert payload["totals"] == {"total": 3, "with_transcript": 1, "processing": 1, "failed": 1}
    rows = {row["episode_id"]: row for row in payload["episodes"]}
    assert rows[str(done["_id"])]["has_transcript"] is True
    assert rows[str(working["_id"])]["task_status"] == "processing"
    assert rows[str(working["_id"])]["progress"] == 40
    assert rows[str(failed["_id"])]["error"] == "no audio"


def test_batch_status_empty_ids_returns_zero_totals():
    from tests.conftest import MockDB

    db = MockDB()
    http, headers = make_client(db)
    response = http.get("/api/transcripts/batch/status", headers=headers)
    assert response.status_code == 200
    assert response.get_json()["data"]["totals"]["total"] == 0
