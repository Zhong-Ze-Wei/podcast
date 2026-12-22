"""音频缓存空间管理。

下载的音频是转录的"原料"而非资产：默认策略是设一个缓存总上限（DB settings，
audio_cache.max_gb，0 = 不限制），超限时按以下顺序回收 media/audio 里的文件：
1. 无单集引用的孤儿文件（历史遗留，最安全）
2. 已有转录的单集的音频（原料已完成使命，最旧优先）
3. 仍超限时，最旧优先回收其余文件

删除文件的同时把对应单集的 has_local_audio 置回 false、清掉 audio_path，
之后再次转录/试听会按 download_if_needed 流程重新下载。
"""
import os
import threading


def _audio_dir():
    from ..config import Config

    return Config.AUDIO_DIR


def get_cache_config(db):
    from ..models.setting import SettingModel

    return SettingModel(db).get_audio_cache()


def get_cache_stats(db):
    """当前缓存占用与上限。"""
    audio_dir = _audio_dir()
    total = 0
    count = 0
    for root, _dirs, files in os.walk(audio_dir):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
                count += 1
            except OSError:
                continue
    config = get_cache_config(db)
    return {
        "total_mb": round(total / 1048576, 1),
        "file_count": count,
        "max_gb": config.get("max_gb", 0),
    }


def _episode_index(db):
    """path 文件名 → (episode_doc, has_transcript)。"""
    index = {}
    for episode in db.episodes.find(
        {"$or": [{"audio_path": {"$exists": True, "$ne": None}},
                 {"local_path": {"$exists": True, "$ne": None}}]},
        {"audio_path": 1, "local_path": 1, "has_transcript": 1}
    ):
        for key in ("audio_path", "local_path"):
            path = episode.get(key)
            if path:
                index[os.path.basename(path)] = (episode, bool(episode.get("has_transcript")))
    return index


def _release_episode(db, episode):
    db.episodes.update_one(
        {"_id": episode["_id"]},
        {"$set": {"has_local_audio": False}, "$unset": {"audio_path": "", "local_path": ""}},
    )


def enforce_cache_limit(db):
    """按上限回收磁盘文件，返回回收统计。"""
    audio_dir = _audio_dir()
    config = get_cache_config(db)
    max_gb = float(config.get("max_gb") or 0)
    if max_gb <= 0:
        return {"deleted": 0, "freed_mb": 0, **get_cache_stats(db)}

    cap_bytes = max_gb * 1073741824

    def scan():
        entries = []
        total = 0
        for root, _dirs, files in os.walk(audio_dir):
            for name in files:
                path = os.path.join(root, name)
                try:
                    stat = os.stat(path)
                except OSError:
                    continue
                entries.append({"path": path, "size": stat.st_size, "mtime": stat.st_mtime,
                                "name": name})
                total += stat.st_size
        return entries, total

    entries, total = scan()
    if total <= cap_bytes:
        return {"deleted": 0, "freed_mb": 0, "total_mb": round(total / 1048576, 1),
                "file_count": len(entries), "max_gb": max_gb}

    episode_index = _episode_index(db)
    transcript_ids = {doc["_id"] for doc in db.transcripts.find({}, {"episode_id": 1})}
    has_transcript = lambda ep: bool(ep and (ep.get("has_transcript") or ep["_id"] in transcript_ids))

    def priority(entry):
        episode = episode_index.get(entry["name"], (None, False))[0]
        if episode is None:
            return 0            # 孤儿文件最先回收
        if has_transcript(episode):
            return 1            # 已转录的原料其次
        return 2                # 其余最后

    deleted = 0
    freed = 0
    for entry in sorted(entries, key=lambda e: (priority(e), e["mtime"])):
        if total <= cap_bytes:
            break
        try:
            os.remove(entry["path"])
        except OSError:
            continue
        # 同目录若因此变空，一并移除空目录，避免残留 ObjectId 目录壳
        try:
            if not os.listdir(os.path.dirname(entry["path"])):
                os.rmdir(os.path.dirname(entry["path"]))
        except OSError:
            pass
        episode, _owned = episode_index.get(entry["name"], (None, False))
        if episode is not None:
            _release_episode(db, episode)
        deleted += 1
        freed += entry["size"]
        total -= entry["size"]

    return {"deleted": deleted, "freed_mb": round(freed / 1048576, 1),
            "total_mb": round(total / 1048576, 1), "file_count": len(entries) - deleted,
            "max_gb": max_gb}


def enforce_async(db):
    """转录完成后在后台线程回收，不阻塞任务返回。"""
    from pymongo import MongoClient
    import os as _os

    def _run():
        try:
            mongo_uri = _os.getenv("MONGO_URI", "mongodb://mongo:27017")
            database = MongoClient(mongo_uri)[_os.getenv("MONGO_DB", "podcast")]
            enforce_cache_limit(database)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()
