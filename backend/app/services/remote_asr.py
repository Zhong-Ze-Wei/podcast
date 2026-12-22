"""Durable ASR jobs leased by an outbound-only local worker."""
import math
import os
import secrets
from datetime import datetime, timedelta
from threading import RLock

from bson import ObjectId
from pymongo import ReturnDocument

LOCK = RLock()
LEASE_SECONDS = 180
MAX_ATTEMPTS = 3
PROVIDERS = {'local_paraformer', 'local_qwen', 'local_spk'}


def enabled():
    return os.getenv('ASR_REMOTE_WORKER_ENABLED') == '1'


def enqueue(db, episode, provider='local_auto', language=None, owner_id=None):
    is_audio = provider == 'audio'
    if not is_audio:
        from .transcription_service import _resolve_local_auto
        if episode.get('has_transcript') or db.transcripts.find_one({'episode_id': episode['_id']}):
            raise ValueError('Episode already has a transcript')
        if provider == 'local_auto':
            provider, language = _resolve_local_auto(db, episode, language)
        if provider not in PROVIDERS:
            raise ValueError('Unsupported remote ASR provider')
    task_id = ('remote-audio-' if is_audio else 'remote-asr-') + str(episode['_id'])
    now = datetime.utcnow()
    with LOCK:
        existing = db.tasks.find_one({'task_id': task_id})
        if existing and existing['status'] in {'pending', 'processing', 'saving'}:
            return task_id
        doc = {'task_id': task_id, 'executor': 'remote_asr', 'task_type': 'download' if is_audio else 'transcribe',
               'episode_id': str(episode['_id']), 'feed_id': str(episode.get('feed_id') or ''),
               'owner_id': owner_id, 'provider': provider, 'language': language or 'auto',
               'status': 'pending', 'progress': 0, 'progress_message': '等待 Mac 下载音频' if is_audio else '等待 Mac 转写设备领取',
               'created_at': now, 'attempts': 0, 'lease_token': '', 'completed_at': None,
               'error_message': None, 'result': None}
        db.tasks.update_one({'task_id': task_id}, {'$set': doc}, upsert=True)
    return task_id


def worker_status(db):
    reconcile_expired(db)
    now = datetime.utcnow()
    workers = list(db.asr_workers.find({}, {'_id': 0, 'name': 1, 'last_seen': 1, 'engines': 1}))
    return {'enabled': enabled(), 'workers': [dict(w, online=(now - w['last_seen']).total_seconds() < 90,
             last_seen=w['last_seen'].isoformat() + 'Z') for w in workers],
            'queued': db.tasks.count_documents({'executor': 'remote_asr', 'status': 'pending'})}


def reconcile_expired(db):
    now = datetime.utcnow()
    with LOCK:
        stale = {'executor': 'remote_asr', 'status': {'$in': ['processing', 'saving']}, 'lease_until': {'$lt': now}}
        for job in db.tasks.find(stale):
            transcript = db.transcripts.find_one({'episode_id': ObjectId(job['episode_id']), 'remote_asr_task': job['task_id']})
            if transcript:
                db.tasks.update_one({'task_id': job['task_id'], 'lease_token': job['lease_token']}, {'$set': {
                    'status': 'completed', 'progress': 100, 'progress_message': '字幕已上传', 'completed_at': now}})
            else:
                db.tasks.update_one({'task_id': job['task_id'], 'lease_token': job['lease_token']}, {'$set': {
                    'status': 'failed' if job['attempts'] >= MAX_ATTEMPTS else 'pending',
                    'progress_message': '设备断开，等待重新领取',
                    'error_message': '转写设备多次中断，请检查 Mac 后手动重试' if job['attempts'] >= MAX_ATTEMPTS else None}})


def claim(db, worker, engines):
    now = datetime.utcnow()
    engines = [p for p in engines if isinstance(p, str) and p in PROVIDERS | {'audio'}]
    db.asr_workers.update_one({'name': worker}, {'$set': {'last_seen': now, 'engines': engines}}, upsert=True)
    with LOCK:
        reconcile_expired(db)
        if not engines:
            return None
        job = db.tasks.find_one_and_update(
            {'executor': 'remote_asr', 'status': 'pending', 'provider': {'$in': engines}},
            {'$set': {'status': 'processing', 'worker': worker, 'lease_token': secrets.token_urlsafe(24),
                      'lease_until': now + timedelta(seconds=LEASE_SECONDS), 'started_at': now,
                      'progress': 5, 'progress_message': 'Mac 已领取，正在准备音频'}, '$inc': {'attempts': 1}},
            sort=[('created_at', 1)], return_document=ReturnDocument.AFTER)
        if not job:
            return None
        episode = db.episodes.find_one({'_id': ObjectId(job['episode_id'])})
        if not episode:
            fail(db, job['task_id'], job['lease_token'], '节目已被删除')
            return None
        from .audio_storage import local_audio_path
        from flask import current_app
        return {**{k: job[k] for k in ('task_id', 'lease_token', 'provider', 'language', 'episode_id')},
                'episode': {k: episode.get(k) for k in ('title', 'guid', 'audio_url')},
                'has_audio': bool(local_audio_path(episode, current_app.config['MEDIA_ROOT']))}


def leased_job(db, task_id, token):
    return db.tasks.find_one({'task_id': task_id, 'executor': 'remote_asr', 'lease_token': token,
                             'status': 'processing', 'lease_until': {'$gt': datetime.utcnow()}})


def heartbeat(db, task_id, token, progress=10, message='Mac 正在转写'):
    job = leased_job(db, task_id, token)
    if not job:
        raise ValueError('Lease expired or job cancelled')
    db.tasks.update_one({'task_id': task_id, 'lease_token': token, 'status': 'processing'}, {'$set': {
        'lease_until': datetime.utcnow() + timedelta(seconds=LEASE_SECONDS),
        'progress': min(90, max(5, int(progress))), 'progress_message': str(message)[:120]}})
    db.asr_workers.update_one({'name': job['worker']}, {'$set': {'last_seen': datetime.utcnow()}})


def fail(db, task_id, token, message):
    job = leased_job(db, task_id, token)
    if not job:
        raise ValueError('Lease expired or job cancelled')
    terminal = job['attempts'] >= MAX_ATTEMPTS
    db.tasks.update_one({'task_id': task_id, 'lease_token': token}, {'$set': {
        'status': 'failed' if terminal else 'pending', 'error_message': str(message)[:300],
        'progress_message': '转写失败，请检查设备后重试' if terminal else '转写中断，等待 Mac 重试',
        'lease_token': '', 'completed_at': datetime.utcnow() if terminal else None}})


def complete(db, task_id, token, payload):
    text = payload.get('text')
    segments = payload.get('segments')
    if not isinstance(text, str) or not text.strip() or len(text) > 2_000_000:
        raise ValueError('Transcript text is empty or too large')
    if not isinstance(segments, list) or len(segments) > 100_000:
        raise ValueError('Invalid transcript segments')
    clean = []
    for seg in segments:
        if not isinstance(seg, dict) or not isinstance(seg.get('text'), str):
            raise ValueError('Invalid transcript segment')
        start, end = seg.get('start', 0), seg.get('end', seg.get('start', 0))
        if not all(isinstance(t, (int, float)) and math.isfinite(t) and 0 <= t <= 86400 for t in (start, end)) or end < start:
            raise ValueError('Invalid transcript timestamps')
        clean.append({'text': seg['text'], 'start': start, 'end': end,
                      **({'speaker': str(seg['speaker'])[:80]} if seg.get('speaker') else {})})
    with LOCK:
        done = db.tasks.find_one({'task_id': task_id, 'lease_token': token, 'status': 'completed'})
        if done:
            return done.get('result') or {'saved': True}
        job = leased_job(db, task_id, token)
        if not job:
            raise ValueError('Lease expired or job cancelled')
        if job['provider'] == 'audio':
            raise ValueError('Audio jobs require an audio upload')
        episode = db.episodes.find_one({'_id': ObjectId(job['episode_id'])})
        if not episode:
            raise ValueError('Episode not found')
        existing = db.transcripts.find_one({'episode_id': episode['_id']})
        if existing and existing.get('remote_asr_task') != task_id:
            raise ValueError('A newer transcript already exists; refusing overwrite')
        db.tasks.update_one({'task_id': task_id, 'lease_token': token}, {'$set': {
            'status': 'saving', 'lease_until': datetime.utcnow() + timedelta(seconds=LEASE_SECONDS)}})
        from .transcription_service import _save_transcript
        _save_transcript(db, episode['_id'], episode, text, clean, job['provider'],
                         language=job['language'], model=str(payload.get('model', 'remote-asr'))[:200])
        db.transcripts.update_one({'episode_id': episode['_id']}, {'$set': {'remote_asr_task': task_id}})
        result = {'saved': True, 'text_length': len(text), 'source': job['provider']}
        db.tasks.update_one({'task_id': task_id, 'lease_token': token}, {'$set': {
            'status': 'completed', 'progress': 100, 'progress_message': 'Mac 转写完成，字幕已上传',
            'result': result, 'error_message': None, 'completed_at': datetime.utcnow()}})
        from .transcription_job_service import mark_completed
        mark_completed(db, job['episode_id'])
        return result


def cancel(db, task_id):
    with LOCK:
        result = db.tasks.update_one({'task_id': task_id, 'executor': 'remote_asr', 'status': {'$in': ['pending', 'processing']}},
            {'$set': {'status': 'cancelled', 'lease_token': '', 'completed_at': datetime.utcnow(), 'progress_message': '已取消'}})
        return result.modified_count == 1
