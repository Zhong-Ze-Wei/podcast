# -*- coding: utf-8 -*-
from bson import ObjectId

from app.services.transcription_job_service import mark_completed, record_jobs
from tests.conftest import MockDB


def test_record_jobs_is_idempotent_and_completion_marks():
    db = MockDB()
    ids = [str(ObjectId()), str(ObjectId())]
    assert record_jobs(db, ids, "local_qwen") == 2
    assert record_jobs(db, ids, "local_qwen") == 2
    assert db.transcription_jobs.count_documents({"status": "queued"}) == 2
    mark_completed(db, ids[0])
    assert db.transcription_jobs.find_one({"episode_id": ids[0]})["status"] == "completed"
