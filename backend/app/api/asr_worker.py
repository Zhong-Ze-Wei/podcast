"""Restricted worker API; its credential grants no user/settings access."""
from datetime import datetime
from pathlib import Path
import tempfile
import hashlib
import hmac
import os
import re
from functools import wraps

from bson import ObjectId
from flask import Blueprint, current_app, jsonify, request, send_file

from .decorators import require_auth
from ..services import remote_asr
from ..services.audio_storage import local_audio_path

asr_worker_bp = Blueprint('asr_worker', __name__)


def worker_only(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        expected = os.getenv('ASR_WORKER_TOKEN_SHA256', '')
        supplied = request.headers.get('Authorization', '').removeprefix('Bearer ')
        digest = hashlib.sha256(supplied.encode()).hexdigest()
        if not remote_asr.enabled() or not expected or not hmac.compare_digest(digest, expected):
            return jsonify(error='Worker authentication required'), 401
        try:
            return fn(*args, **kwargs)
        except ValueError as error:
            return jsonify(error=str(error)), 409
    return wrapped


@asr_worker_bp.get('/status')
@require_auth
def status():
    return jsonify(remote_asr.worker_status(current_app.db))


@asr_worker_bp.post('/claim')
@worker_only
def claim():
    payload = request.get_json() or {}
    name = payload.get('worker', '')
    engines = payload.get('engines', [])
    if not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,50}', name) or not isinstance(engines, list):
        return jsonify(error='Invalid worker identity'), 400
    return jsonify(job=remote_asr.claim(current_app.db, name, engines))


@asr_worker_bp.post('/jobs/<task_id>/<action>')
@worker_only
def update(task_id, action):
    payload = request.get_json() or {}
    token = payload.get('lease_token', '')
    if not token:
        return jsonify(error='Missing lease token'), 400
    if action == 'heartbeat':
        remote_asr.heartbeat(current_app.db, task_id, token, payload.get('progress', 10), payload.get('message', 'Mac 正在转写'))
    elif action == 'complete':
        return jsonify(remote_asr.complete(current_app.db, task_id, token, payload))
    elif action == 'fail':
        remote_asr.fail(current_app.db, task_id, token, payload.get('error', 'ASR worker failed'))
    else:
        return jsonify(error='Unknown worker action'), 404
    return jsonify(ok=True)


@asr_worker_bp.get('/jobs/<task_id>/audio')
@worker_only
def audio(task_id):
    job = remote_asr.leased_job(current_app.db, task_id, request.headers.get('X-ASR-Lease', ''))
    if not job:
        return jsonify(error='Lease expired'), 409
    episode = current_app.db.episodes.find_one({'_id': ObjectId(job['episode_id'])})
    path = local_audio_path(episode or {}, current_app.config['MEDIA_ROOT'])
    if not path:
        return jsonify(error='Audio unavailable'), 404
    return send_file(path, conditional=True)

@asr_worker_bp.put('/jobs/<task_id>/audio')
@worker_only
def upload_audio(task_id):
    db = current_app.db
    lease = request.headers.get('X-ASR-Lease', '')
    job = remote_asr.leased_job(db, task_id, lease)
    if not job or job['provider'] != 'audio':
        raise ValueError('No active audio lease')
    directory = Path(current_app.config['MEDIA_ROOT']) / 'audio'
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"mac_{job['episode_id']}.m4a"
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as file:
        temporary = Path(file.name)
        try:
            header = request.stream.read(12)
            if len(header) != 12 or header[4:8] != b'ftyp':
                raise ValueError('Expected M4A audio')
            file.write(header)
            size = len(header)
            while block := request.stream.read(1024 * 1024):
                size += len(block)
                if size > 120 * 1024 * 1024:
                    raise ValueError('Audio exceeds 120 MiB')
                file.write(block)
            file.close()
            with remote_asr.LOCK:
                if not remote_asr.leased_job(db, task_id, lease):
                    raise ValueError('Audio lease expired')
                episode = db.episodes.find_one({'_id': ObjectId(job['episode_id'])})
                if not episode:
                    raise ValueError('Episode no longer exists')
                if not local_audio_path(episode, current_app.config['MEDIA_ROOT']):
                    temporary.replace(target)
                    db.episodes.update_one({'_id': episode['_id']}, {'$set': {
                        'local_path': str(target), 'has_local_audio': True,
                        'updated_at': datetime.utcnow(),
                    }})
                db.tasks.update_one({'task_id': task_id, 'lease_token': lease}, {'$set': {
                    'status': 'completed', 'progress': 100, 'completed_at': datetime.utcnow(),
                    'progress_message': '音频已同步', 'error_message': None,
                }})
        finally:
            temporary.unlink(missing_ok=True)
    return jsonify(ok=True)
