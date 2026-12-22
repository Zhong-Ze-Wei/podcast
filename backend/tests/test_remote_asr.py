"""Lease and persistence integration tests against an isolated Mongo database.

Set TEST_MONGO_URI to run, e.g. mongodb://127.0.0.1:27019.
"""
import hashlib
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from bson import ObjectId
from flask import Flask
from pymongo import MongoClient
import pytest

from app.api.asr_worker import asr_worker_bp
from app.api.settings import settings_bp
from app.services import remote_asr as service


@pytest.fixture
def app(monkeypatch, tmp_path):
    uri = os.getenv('TEST_MONGO_URI')
    if not uri:
        pytest.skip('TEST_MONGO_URI is required for Mongo lease integration tests')
    mongo = MongoClient(uri, serverSelectionTimeoutMS=3000)
    name = 'podcast_test_' + uuid.uuid4().hex
    app = Flask(__name__)
    app.config.update(AUTH_REQUIRED=True, JWT_SECRET='test', MEDIA_ROOT=str(tmp_path), TRANSCRIPTION_AI_NORMALIZE_ENABLED=False)
    app.db = mongo[name]
    app.db.tasks.create_index('task_id', unique=True)
    app.db.transcripts.create_index([('owner_id', 1), ('episode_id', 1)], unique=True)
    app.register_blueprint(asr_worker_bp, url_prefix='/api/asr-worker')
    app.register_blueprint(settings_bp, url_prefix='/api/settings')
    monkeypatch.setenv('ASR_REMOTE_WORKER_ENABLED', '1')
    monkeypatch.setenv('ASR_WORKER_TOKEN_SHA256', hashlib.sha256(b'worker-secret').hexdigest())
    with app.app_context():
        yield app
    mongo.drop_database(name)
    mongo.close()


def queued(app):
    episode = {'_id': ObjectId(), 'title': '测试中文节目', 'owner_id': 'owner', 'audio_url': 'https://example.com/audio.mp3'}
    app.db.episodes.insert_one(episode)
    task = service.enqueue(app.db, episode, owner_id='owner')
    return episode, task


def result():
    return {'text': '这是一段真实格式的字幕。', 'segments': [{'start': 0, 'end': 3, 'text': '这是一段真实格式的字幕。'}], 'model': 'test-asr'}


def test_offline_queue_deduplicates_and_only_one_worker_claims(app):
    episode, task = queued(app)
    assert service.enqueue(app.db, episode) == task
    assert app.db.tasks.count_documents({}) == 1
    def claim():
        with app.app_context():
            return service.claim(app.db, 'mac', ['local_paraformer'])
    with ThreadPoolExecutor(4) as pool:
        jobs = list(pool.map(lambda _: claim(), range(4)))
    assert sum(job is not None for job in jobs) == 1
    assert service.worker_status(app.db)['workers'][0]['online']


def test_expired_lease_is_reclaimed_and_old_result_is_rejected(app):
    _, task = queued(app)
    first = service.claim(app.db, 'mac', ['local_paraformer'])
    app.db.tasks.update_one({'task_id': task}, {'$set': {'lease_until': datetime.utcnow() - timedelta(seconds=1)}})
    second = service.claim(app.db, 'mac', ['local_paraformer'])
    assert first['lease_token'] != second['lease_token']
    with pytest.raises(ValueError, match='Lease'):
        service.complete(app.db, task, first['lease_token'], result())
    service.complete(app.db, task, second['lease_token'], result())
    assert app.db.transcripts.count_documents({}) == 1


def test_upload_is_idempotent_and_does_not_expose_lease_in_result(app):
    _, task = queued(app)
    job = service.claim(app.db, 'mac', ['local_paraformer'])
    first = service.complete(app.db, task, job['lease_token'], result())
    assert service.complete(app.db, task, job['lease_token'], result()) == first
    assert 'lease_token' not in first
    assert app.db.transcripts.count_documents({}) == 1
    assert app.db.episodes.find_one({})['has_transcript']


def test_status_requeues_expired_work_even_without_worker_polling(app):
    _, task = queued(app)
    job = service.claim(app.db, 'mac', ['local_paraformer'])
    app.db.tasks.update_one({'task_id': task}, {'$set': {'lease_until': datetime.utcnow() - timedelta(seconds=1)}})
    app.db.asr_workers.update_one({'name': 'mac'}, {'$set': {'last_seen': datetime.utcnow() - timedelta(seconds=100)}})
    status = service.worker_status(app.db)
    assert status['queued'] == 1
    assert not status['workers'][0]['online']
    assert service.leased_job(app.db, task, job['lease_token']) is None


def test_newer_transcript_is_never_overwritten(app):
    episode, task = queued(app)
    job = service.claim(app.db, 'mac', ['local_paraformer'])
    app.db.transcripts.insert_one({'episode_id': episode['_id'], 'owner_id': 'owner', 'text': 'new version'})
    with pytest.raises(ValueError, match='newer'):
        service.complete(app.db, task, job['lease_token'], result())
    assert app.db.transcripts.find_one({})['text'] == 'new version'


def test_cancel_revokes_audio_access_and_upload(app):
    _, task = queued(app)
    job = service.claim(app.db, 'mac', ['local_paraformer'])
    assert service.cancel(app.db, task)
    assert service.leased_job(app.db, task, job['lease_token']) is None
    with pytest.raises(ValueError):
        service.complete(app.db, task, job['lease_token'], result())


def test_failure_retries_are_bounded(app):
    _, task = queued(app)
    for _ in range(3):
        job = service.claim(app.db, 'mac', ['local_paraformer'])
        service.fail(app.db, task, job['lease_token'], 'model unavailable')
    assert service.claim(app.db, 'mac', ['local_paraformer']) is None
    assert app.db.tasks.find_one({})['status'] == 'failed'


def test_backend_restart_preserves_worker_jobs(app):
    from app.services.task_queue import TaskQueue
    _, task = queued(app)
    queue = TaskQueue()
    queue.set_db(app.db)
    assert queue.recover_interrupted_tasks() == 0
    assert app.db.tasks.find_one({'task_id': task})['status'] == 'pending'
    queue.executor.shutdown()
    queue.transcript_executor.shutdown()


def test_worker_credential_cannot_read_settings_or_replace_lease(app):
    queued(app)
    client = app.test_client()
    headers = {'Authorization': 'Bearer worker-secret'}
    assert client.post('/api/asr-worker/claim', json={}).status_code == 401
    assert client.get('/api/settings/llm', headers=headers).status_code == 401
    response = client.post('/api/asr-worker/claim', headers=headers, json={'worker': 'mac', 'engines': ['local_paraformer']})
    assert response.status_code == 200
    job = response.json['job']
    assert client.post(f"/api/asr-worker/jobs/{job['task_id']}/complete", headers=headers,
                       json={**result(), 'lease_token': 'stale'}).status_code == 409


@pytest.mark.parametrize('segments', [[{'start': -1, 'end': 1, 'text': 'bad'}], [{'start': 2, 'end': 1, 'text': 'bad'}], 'bad'])
def test_invalid_segments_are_rejected_before_saving(app, segments):
    _, task = queued(app)
    job = service.claim(app.db, 'mac', ['local_paraformer'])
    with pytest.raises(ValueError):
        service.complete(app.db, task, job['lease_token'], {**result(), 'segments': segments})
    assert app.db.transcripts.count_documents({}) == 0


def test_registered_reader_can_play_and_observe_mac_transcript(app):
    from pathlib import Path
    import wave

    from app import register_media_routes
    from app.api.admin import admin_bp
    from app.api.auth import auth_bp
    from app.api.episodes import episodes_bp
    from app.api.transcripts import transcripts_bp

    app.register_blueprint(auth_bp, url_prefix="/api/auth")
    app.register_blueprint(admin_bp, url_prefix="/api/admin")
    app.register_blueprint(episodes_bp, url_prefix="/api/episodes")
    app.register_blueprint(transcripts_bp, url_prefix="/api/transcripts")
    register_media_routes(app)
    client = app.test_client()
    admin = client.post("/api/auth/register", json={"email": "admin@example.com", "password": "test-pass-123"})
    assert admin.status_code == 201
    new_user = {"email": "reader@example.com", "password": "test-pass-456"}
    registered = client.post("/api/auth/register", json=new_user)
    assert registered.status_code == 201
    assert client.post("/api/auth/login", json=new_user).status_code == 403
    reader_id = registered.json["data"]["user"]["id"]
    admin_headers = {"Authorization": "Bearer " + admin.json["data"]["token"]}
    approved = client.patch(f"/api/admin/users/{reader_id}", headers=admin_headers, json={"status": "active"})
    assert approved.status_code == 200
    login = client.post("/api/auth/login", json=new_user)
    assert login.status_code == 200
    headers = {"Authorization": "Bearer " + login.json["data"]["token"]}
    worker = {"Authorization": "Bearer worker-secret"}

    audio = Path(app.config["MEDIA_ROOT"]) / "sample.wav"
    with wave.open(str(audio), "wb") as sample:
        sample.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        sample.writeframes(b"\x00\x00" * 8000)
    episode = {
        "_id": ObjectId(), "title": "云端联验", "local_path": str(audio),
        "guid": "youtube:mxxnPjriIyU", "audio_type": "video/youtube",
        "updated_at": datetime.utcnow(),
    }
    app.db.episodes.insert_one(episode)
    playback = client.get("/api/media/sample.wav", headers={**headers, "Range": "bytes=0-43"})
    assert playback.status_code == 206 and playback.data.startswith(b"RIFF")
    stream = f"/api/episodes/{episode['_id']}/stream"
    assert client.get(stream).status_code == 401
    cached = client.get(stream, query_string={"token": login.json["data"]["token"]},
                        headers={"Range": "bytes=0-43"})
    assert cached.status_code == 206 and cached.data == playback.data

    revision_url = "/api/episodes/library-revision"
    before = client.get(revision_url, headers=headers).json["data"]
    transcript_url = f"/api/transcripts/{episode['_id']}"
    submitted = client.post(transcript_url, headers=headers, json={"provider": "local_paraformer"})
    assert submitted.status_code == 200
    task = submitted.json["data"]["task_id"]
    claimed = client.post("/api/asr-worker/claim", headers=worker, json={
        "worker": "mac", "engines": ["local_paraformer"],
    }).json["job"]
    assert claimed["task_id"] == task and claimed["has_audio"]
    lease = claimed["lease_token"]
    fetched = client.get(f"/api/asr-worker/jobs/{task}/audio", headers={**worker, "X-ASR-Lease": lease})
    assert fetched.status_code == 200 and fetched.data == audio.read_bytes()
    completed = client.post(f"/api/asr-worker/jobs/{task}/complete", headers=worker,
                            json={**result(), "lease_token": lease})
    assert completed.status_code == 200
    assert client.get(transcript_url, headers=headers).json["data"]["text"] == result()["text"]
    after = client.get(revision_url, headers=headers).json["data"]
    assert after["transcripts"]["count"] == before["transcripts"]["count"] + 1
    assert after["episodes"] != before["episodes"]


def test_mac_audio_job_upload_requires_worker_and_current_lease(app):
    client = app.test_client()
    episode = {'guid': 'youtube:mxxnPjriIyU', 'title': 'Audio sample', 'has_transcript': True}
    episode['_id'] = app.db.episodes.insert_one(episode).inserted_id
    task = service.enqueue(app.db, episode, provider='audio')
    assert service.enqueue(app.db, episode, provider='audio') == task
    worker = {'Authorization': 'Bearer worker-secret'}
    claim = client.post('/api/asr-worker/claim', headers=worker,
                        json={'worker': 'mac', 'engines': ['audio']}).json['job']
    url = f'/api/asr-worker/jobs/{task}/audio'
    media = b'\x00\x00\x00\x18ftypM4A ' + bytes(1200)
    assert client.put(url, data=media).status_code == 401
    assert client.put(url, headers={**worker, 'X-ASR-Lease': 'wrong'}, data=media).status_code == 409
    assert client.put(url, headers={**worker, 'X-ASR-Lease': claim['lease_token']}, data=media).status_code == 200
    assert app.db.tasks.find_one({'task_id': task})['status'] == 'completed'
    assert app.db.episodes.find_one({'_id': episode['_id']})['has_local_audio']
