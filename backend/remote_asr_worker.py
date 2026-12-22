"""Mac worker: claim over HTTPS, transcribe locally, upload only subtitles.

Run with PODCAST_WORKER_ENV pointing to a private dotenv file. No database or
cloud model key is needed on this process. It never opens a listening port.
"""
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import sys
import time
from urllib.parse import urljoin, urlsplit

import requests
from dotenv import load_dotenv

load_dotenv(os.environ['PODCAST_WORKER_ENV'], override=True)

BASE = os.environ['PODCAST_WORKER_URL'].rstrip('/')
if urlsplit(BASE).scheme != 'https':
    raise RuntimeError('Worker server must use HTTPS')
TOKEN = os.environ['PODCAST_WORKER_TOKEN']
NAME = os.getenv('PODCAST_WORKER_NAME', 'mac')
ROOT = Path(os.environ['PODCAST_WORKER_CACHE'])
ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
ENGINES = {'local_paraformer': ('ASR_PARAFORMER_URL', 'com.zz.capswriter.paraformer'),
           'local_qwen': ('ASR_QWEN_URL', 'com.zz.capswriter.qwen-mlx'),
           'local_spk': ('ASR_SPK_URL', 'com.zz.funasr-spk')}


def api(path, data=None):
    # The worker token goes only to the configured origin; redirects are refused.
    response = requests.post(BASE + path, json=data or {}, headers={'Authorization': 'Bearer ' + TOKEN},
                             timeout=(10, 90), allow_redirects=False)
    if response.status_code == 409:
        raise RuntimeError('Job lease expired or cancelled')
    response.raise_for_status()
    if response.is_redirect:
        raise RuntimeError('Worker endpoint redirected')
    return response.json()


def ensure_engine(provider):
    key, label = ENGINES[provider]
    url = urlsplit(os.environ[key])
    def reachable():
        try:
            with socket.create_connection((url.hostname, url.port), timeout=2):
                return True
        except OSError:
            return False
    if reachable():
        return
    target = f'gui/{os.getuid()}/{label}'
    started = subprocess.run(['launchctl', 'kickstart', target], capture_output=True)
    if started.returncode:
        plist = Path.home() / 'Library' / 'LaunchAgents' / (label + '.plist')
        subprocess.run(['launchctl', 'bootstrap', f'gui/{os.getuid()}', str(plist)], check=True, capture_output=True)
        subprocess.run(['launchctl', 'kickstart', target], check=True, capture_output=True)
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if reachable():
            return
        time.sleep(3)
    raise RuntimeError('Local ASR engine did not start')


def save_download(response, target):
    response.raise_for_status()
    total = 0
    with target.open('wb') as output:
        for block in response.iter_content(1024 * 1024):
            total += len(block)
            if total > 2 * 1024**3:
                raise ValueError('Audio exceeds 2 GiB')
            output.write(block)
    return str(target)


def download_public(url, target):
    # User-provided feed URLs must not reach the Mac LAN or metadata services.
    session = requests.Session()
    session.trust_env = False
    for _ in range(6):
        parsed = urlsplit(url)
        if parsed.scheme not in {'https', 'http'} or parsed.username or parsed.password:
            raise ValueError('Invalid audio URL')
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80))
        if not addresses or any(not ipaddress.ip_address(address[4][0]).is_global for address in addresses):
            raise ValueError('Private audio destinations are blocked')
        with session.get(url, stream=True, timeout=(15, 60), allow_redirects=False) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers['Location'])
                continue
            return save_download(response, target)
    raise ValueError('Too many audio redirects')


def audio_file(job, folder):
    target = folder / 'audio'
    if job['has_audio']:
        headers = {'Authorization': 'Bearer ' + TOKEN, 'X-ASR-Lease': job['lease_token']}
        with requests.get(BASE + '/jobs/' + job['task_id'] + '/audio', headers=headers,
                          stream=True, timeout=(15, 60), allow_redirects=False) as response:
            if response.is_redirect:
                raise ValueError('Audio endpoint redirected')
            return save_download(response, target)
    episode = job['episode']
    guid = episode.get('guid') or ''
    if re.fullmatch(r'youtube:[a-zA-Z0-9_-]{11}', guid):
        from app.services.youtube_service import YouTubeService
        path, error = YouTubeService.download_audio(guid.split(':', 1)[1])
    elif re.fullmatch(r'bilibili:BV[a-zA-Z0-9]+', guid):
        from app.services.bilibili_service import BilibiliService
        path, error = BilibiliService.download_audio(guid.split(':', 1)[1])
    else:
        return download_public(episode.get('audio_url') or '', target)
    if error or not path:
        raise RuntimeError('Source audio download failed')
    return path


def sync_audio(job, folder, stage):
    target = folder / 'playback.m4a'
    if not target.exists():
        guid = job['episode'].get('guid') or ''
        if re.fullmatch(r'youtube:[a-zA-Z0-9_-]{11}', guid):
            source = folder / 'source.m4a'
            args = [sys.executable, '-m', 'yt_dlp', '--no-playlist', '--no-progress',
                    '--socket-timeout', '20', '--retries', '1', '--max-filesize', '120M',
                    '-f', 'bestaudio[protocol=https][ext=m4a]/bestaudio[protocol=https]',
                    '-o', str(source)]
            runtime = os.getenv('PODCAST_YTDLP_JS_RUNTIME')
            if runtime:
                args.extend(['--js-runtimes', runtime])
            args.append('https://www.youtube.com/watch?v=' + guid.split(':', 1)[1])
            try:
                subprocess.run(args, check=True, capture_output=True, timeout=600)
            except subprocess.CalledProcessError:
                source = Path(audio_file(job, folder))
        else:
            source = Path(audio_file(job, folder))
        temporary = folder / 'encoding.m4a'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(source),
                        '-vn', '-c:a', 'aac', '-b:a', '64k', '-movflags', '+faststart',
                        str(temporary)], check=True, capture_output=True, timeout=600)
        temporary.replace(target)
        source.unlink(missing_ok=True)
    stage.update(progress=80, message='Mac 正在同步音频')
    headers = {'Authorization': 'Bearer ' + TOKEN, 'X-ASR-Lease': job['lease_token'],
               'Content-Type': 'audio/mp4'}
    with target.open('rb') as media:
        response = requests.put(BASE + '/jobs/' + job['task_id'] + '/audio', data=media,
                                headers=headers, timeout=(10, 600), allow_redirects=False)
        response.raise_for_status()
        if response.is_redirect or not response.json().get('ok'):
            raise RuntimeError('Audio upload was not acknowledged')
    target.unlink()


def process(job):
    task_id, lease = job['task_id'], job['lease_token']
    if not re.fullmatch(r'remote-(?:asr|audio)-[a-f0-9]{24}', task_id):
        raise ValueError('Invalid job id')
    folder = ROOT / task_id
    folder.mkdir(exist_ok=True, mode=0o700)
    result_file = folder / 'result.json'
    stop = threading.Event()
    stage = {'progress': 10, 'message': 'Mac 正在准备音频和模型'}
    def heartbeat():
        while not stop.wait(25):
            try:
                api(f'/jobs/{task_id}/heartbeat', {'lease_token': lease, **stage})
            except Exception:
                # Keep the local result if the connection is lost; a new lease
                # can upload that result without running inference again.
                pass
    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    audio_path = None
    try:
        if job['provider'] == 'audio':
            stage.update(progress=15, message='Mac 正在下载音频')
            sync_audio(job, folder, stage)
            print(f'Completed {task_id}', flush=True)
            return
        result = json.loads(result_file.read_text()) if result_file.exists() else None
        if not result or result.get('provider') != job['provider'] or result.get('language') != job['language']:
            ensure_engine(job['provider'])
            audio_path = audio_file(job, folder)
            stage.update(progress=25, message='Mac 正在识别音频，完成后上传字幕')
            from app.services.local_asr_service import transcribe_capswriter, transcribe_spk
            if job['provider'] == 'local_spk':
                text, segments, model = transcribe_spk(audio_path)
            else:
                text, segments, model = transcribe_capswriter(audio_path,
                    engine='qwen' if job['provider'] == 'local_qwen' else 'paraformer', language=job['language'])
            result = {'text': text, 'segments': segments, 'model': model,
                      'provider': job['provider'], 'language': job['language']}
            temporary = result_file.with_suffix('.tmp')
            temporary.write_text(json.dumps(result, ensure_ascii=False))
            temporary.replace(result_file)
        stage.update(progress=90, message='Mac 已完成识别，正在上传字幕')
        api(f'/jobs/{task_id}/complete', {**result, 'lease_token': lease})
        if audio_path and Path(audio_path).is_relative_to(Path(os.environ['MEDIA_ROOT'])):
            Path(audio_path).unlink(missing_ok=True)
        (folder / 'audio').unlink(missing_ok=True)
        print(f'Completed {task_id}', flush=True)
    except Exception as error:
        print(f'Job {task_id}: {type(error).__name__}', flush=True)
        try:
            api(f'/jobs/{task_id}/fail', {'lease_token': lease, 'error': 'Mac 转写或上传失败：' + type(error).__name__})
        except Exception:
            pass
        time.sleep(15)
    finally:
        stop.set()
        thread.join(timeout=2)


def main():
    from flask import Flask
    from app.config import Config
    app = Flask('remote-asr-worker')
    app.config.from_object(Config)
    Config.init_dirs()
    with app.app_context():
        while True:
            try:
                job = api('/claim', {'worker': NAME, 'engines': [*ENGINES, 'audio']}).get('job')
                if job:
                    process(job)
                else:
                    time.sleep(15)
            except Exception as error:
                print(f'Waiting for server: {type(error).__name__}', flush=True)
                time.sleep(20)


if __name__ == '__main__':
    os.umask(0o077)
    main()
