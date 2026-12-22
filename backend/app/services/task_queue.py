# -*- coding: utf-8 -*-
"""
异步任务队列服务

使用 ThreadPoolExecutor 实现轻量级异步任务队列
MVP阶段使用内存存储，后续可替换为 Redis + Celery
"""
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import RLock
from typing import Callable, Any, Optional
import uuid
import logging
from bson import ObjectId
from bson.errors import InvalidId

logger = logging.getLogger(__name__)


class TaskQueue:
    """异步任务队列管理器"""

    def __init__(self, max_workers: int = 3):
        self.executor = ThreadPoolExecutor(max_workers=max_workers)
        # 慢速字幕批次单独排队，避免占满工作线程后阻塞新视频列表同步。
        self.transcript_executor = ThreadPoolExecutor(max_workers=1)
        self.tasks = {}  # 内存存储，task_id -> task_info
        self._futures = {}
        self._lock = RLock()
        self._db = None
        self._app = None

    def set_db(self, db):
        """设置数据库连接 (用于持久化任务状态)"""
        self._db = db

    def set_app(self, app):
        """Set Flask app so worker threads can use current_app/get_db."""
        self._app = app

    def recover_interrupted_tasks(self) -> int:
        """Mark persisted in-progress tasks missing from memory as failed.

        Worker threads are process-local. After a backend restart, MongoDB may
        still contain pending/processing tasks even though their threads no
        longer exist. Recovering them keeps the UI from showing fake progress
        and returns episodes to a retryable state.
        """
        if self._db is None:
            return 0

        stale_tasks = list(self._db.tasks.find({
            "status": {"$in": ["pending", "processing"]},
            "executor": {"$ne": "remote_asr"},
        }))
        recovered = 0
        now = datetime.utcnow()
        message = "Backend restarted before this task completed. Please retry the operation."

        for task in stale_tasks:
            task_id = task.get("task_id")
            if task_id in self.tasks:
                continue

            self._db.tasks.update_one(
                {"task_id": task_id},
                {"$set": {
                    "status": "failed",
                    "error_message": message,
                    "completed_at": now,
                }},
            )
            self._rollback_episode_for_interrupted_task(task, message, now)
            recovered += 1

        if recovered:
            logger.warning("Recovered %s interrupted task(s) after backend startup", recovered)
        return recovered

    def _rollback_episode_for_interrupted_task(self, task: dict, message: str, now: datetime) -> None:
        episode_id = task.get("episode_id")
        if not episode_id:
            return

        try:
            episode_oid = ObjectId(episode_id)
        except (InvalidId, TypeError):
            return

        episode = self._db.episodes.find_one({"_id": episode_oid})
        if not episode:
            return

        task_type = task.get("task_type")
        status = episode.get("status")
        operations = {
            "download": ("downloading", "last_download_error"),
            "transcribe": ("transcribing", "last_transcript_error"),
            "summarize": ("summarizing", "last_summary_error"),
            "translate": ("summarizing", "last_summary_error"),
        }
        operation = operations.get(task_type)
        if operation is None or status != operation[0]:
            return
        if episode.get("has_summary"):
            next_status = "summarized"
        elif episode.get("has_transcript"):
            next_status = "transcribed"
        elif episode.get("local_path") or episode.get("audio_path"):
            next_status = "downloaded"
        else:
            next_status = "new"
        updates = {"updated_at": now, "status": next_status, operation[1]: message}
        self._db.episodes.update_one({"_id": episode_oid}, {"$set": updates})

    def submit_unique(self, task_type: str, func: Callable, *args, dedup_key: str, **kwargs) -> str:
        """同一业务操作只保留一个活动任务；终态后允许再次提交。"""
        with self._lock:
            for task in self.tasks.values():
                if task.get("dedup_key") == dedup_key and task["status"] in {"pending", "processing"}:
                    return task["task_id"]
            return self.submit(task_type, func, *args, dedup_key=dedup_key, **kwargs)

    def submit_silent(self, task_type: str, func: Callable, *args, dedup_key: str, **kwargs) -> str:
        """后台维护类任务：与 submit_unique 同样去重，但不进任务库、不出现在任务面板。

        定时刷新每十几分钟就会跑一次，写进 tasks 只会把用户自己的操作历史淹掉；
        进度仍留在内存里，供「更新动态」读取。
        """
        with self._lock:
            for task in self.tasks.values():
                if task.get("dedup_key") == dedup_key and task["status"] in {"pending", "processing"}:
                    return task["task_id"]
            return self.submit(task_type, func, *args, dedup_key=dedup_key, silent=True, **kwargs)

    def submit(
        self,
        task_type: str,
        func: Callable,
        episode_id: str = None,
        feed_id: str = None,
        owner_id: str = None,
        on_failure: Optional[Callable[[Exception], Any]] = None,
        on_success: Optional[Callable[[Any], Any]] = None,
        *args,
        report_period: dict = None,
        report_context: dict = None,
        dedup_key: str = None,
        silent: bool = False,
        **kwargs
    ) -> str:
        """
        提交异步任务

        Args:
            task_type: 任务类型 (download, transcribe, summarize, refresh)
            func: 要执行的函数
            episode_id: 关联的episode ID
            feed_id: 关联的feed ID
            *args, **kwargs: 传递给func的参数

        Returns:
            task_id: 任务ID
        """
        task_id = str(uuid.uuid4())
        now = datetime.utcnow()

        # 创建任务记录
        task_info = {
            "task_id": task_id,
            "task_type": task_type,
            "episode_id": episode_id,
            "feed_id": feed_id,
            "owner_id": owner_id,
            "status": "pending",
            "progress": 0,
            "result": None,
            "error_message": None,
            "created_at": now,
            "started_at": None,
            "completed_at": None
        }
        if report_period is not None:
            task_info["report_period"] = {"type": report_period["type"], "start": report_period["start"]}
        if report_context is not None:
            task_info["report_context"] = _to_mongo_safe(report_context)
        if dedup_key is not None:
            task_info["dedup_key"] = dedup_key
        if silent:
            task_info["silent"] = True

        # 包装函数以更新状态
        def wrapper():
            if not self._update_status(task_id, "processing", started_at=datetime.utcnow()):
                return None
            try:
                # 执行任务，传入 progress_callback
                def run_func():
                    return func(
                        *args,
                        progress_callback=lambda p: self._update_progress(task_id, p),
                        **kwargs
                    )

                if self._app is not None:
                    with self._app.app_context():
                        result = run_func()
                else:
                    result = run_func()
                self._update_status(
                    task_id,
                    "completed",
                    progress=100,
                    result=result,
                    completed_at=datetime.utcnow()
                )
                if on_success is not None:
                    try:
                        if self._app is not None:
                            with self._app.app_context():
                                on_success(result)
                        else:
                            on_success(result)
                    except Exception:
                        logger.exception(f"Success callback for task {task_id} failed")
                return result
            except Exception as e:
                logger.exception(f"Task {task_id} failed: {e}")
                if on_failure is not None:
                    try:
                        if self._app is not None:
                            with self._app.app_context():
                                on_failure(e)
                        else:
                            on_failure(e)
                    except Exception:
                        logger.exception(f"Failure callback for task {task_id} failed")
                self._update_status(
                    task_id,
                    "failed",
                    error_message=str(e),
                    completed_at=datetime.utcnow()
                )
                raise

        # 注册 Future 与任务状态必须在同一个锁内，避免取消与开始执行竞争。
        with self._lock:
            if self._db is not None and not silent:
                self._db.tasks.insert_one(task_info.copy())
            self.tasks[task_id] = task_info
            try:
                executor = self.transcript_executor if task_type == "fetch_transcripts" else self.executor
                future = executor.submit(wrapper)
            except Exception as error:
                try:
                    self._update_status(task_id, "failed", error_message=str(error),
                                        completed_at=datetime.utcnow())
                finally:
                    self.tasks.pop(task_id, None)
                raise
            self._futures[task_id] = future
            future.add_done_callback(lambda _: self._forget_future(task_id))

        logger.info(f"Task submitted: {task_id} ({task_type})")
        return task_id

    def _forget_future(self, task_id: str):
        with self._lock:
            self._futures.pop(task_id, None)

    def _update_status(self, task_id: str, status: str, **kwargs) -> bool:
        """更新任务状态"""
        kwargs = {key: _to_mongo_safe(value) for key, value in kwargs.items()}
        with self._lock:
            task = self.tasks.get(task_id)
            if not task or task["status"] in {"completed", "failed", "cancelled"}:
                return False
            update_doc = {"status": status, **kwargs}
            task.update(update_doc)
            if self._db is not None and not task.get("silent"):
                self._db.tasks.update_one({"task_id": task_id}, {"$set": update_doc})
            return True

    def _update_progress(self, task_id: str, progress):
        """更新任务进度，progress 支持数字或 (percent, message) 元组"""
        message = None
        if isinstance(progress, tuple):
            progress, message = progress
        with self._lock:
            task = self.tasks.get(task_id)
            if not task or task["status"] in {"completed", "failed", "cancelled"}:
                return
            updates = {"progress": progress}
            if message is not None:
                updates["progress_message"] = message
            task.update(updates)
            if self._db is not None and not task.get("silent"):
                self._db.tasks.update_one({"task_id": task_id}, {"$set": updates})

    def get_status(self, task_id: str) -> Optional[dict]:
        """获取任务状态"""
        # 先从内存获取
        with self._lock:
            if task_id in self.tasks:
                return self.tasks[task_id].copy()

        # 从数据库获取
        if self._db is not None:
            task = self._db.tasks.find_one({"task_id": task_id})
            if task:
                # 转换ObjectId等
                task["_id"] = str(task["_id"]) if task.get("_id") else None
                if task.get("episode_id"):
                    task["episode_id"] = str(task["episode_id"])
                if task.get("feed_id"):
                    task["feed_id"] = str(task["feed_id"])
                return task

        return None

    def get_all_tasks(
        self,
        status: str = None,
        task_type: str = None,
        limit: int = 50
    ) -> list:
        """获取任务列表"""
        if self._db is not None:
            query = {}
            if status:
                query["status"] = status
            if task_type:
                query["task_type"] = task_type

            tasks = list(
                self._db.tasks.find(query)
                .sort("created_at", -1)
                .limit(limit)
            )

            # 转换格式
            for task in tasks:
                task["_id"] = str(task["_id"]) if task.get("_id") else None
                if task.get("episode_id"):
                    task["episode_id"] = str(task["episode_id"])
                if task.get("feed_id"):
                    task["feed_id"] = str(task["feed_id"])

            return tasks

        # 从内存获取
        result = list(self.tasks.values())
        if status:
            result = [t for t in result if t["status"] == status]
        if task_type:
            result = [t for t in result if t["task_type"] == task_type]
        result = sorted(result, key=lambda x: x["created_at"], reverse=True)
        return result[:limit] if limit else result

    def can_cancel(self, task_id: str) -> bool:
        """只有仍在本进程排队的 Future 可以被安全取消。"""
        with self._lock:
            task = self.tasks.get(task_id)
            future = self._futures.get(task_id)
            return bool(task and task["status"] == "pending" and future
                        and not future.running() and not future.done())

    def cancel(self, task_id: str) -> bool:
        """真正移除尚未执行的任务；运行中的线程不伪装成已停止。"""
        with self._lock:
            task = self.tasks.get(task_id)
            if not task:
                return False
            if task["status"] == "cancelled":
                return True
            if task["status"] != "pending":
                return False
            future = self._futures.get(task_id)
            if future is None or not future.cancel():
                return False
            now = datetime.utcnow()
            self._update_status(task_id, "cancelled", completed_at=now)
            if self._db is not None:
                self._rollback_episode_for_interrupted_task(task, "Cancelled by user", now)
            return True

    def shutdown(self, wait: bool = True):
        """关闭任务队列"""
        self.executor.shutdown(wait=wait)
        self.transcript_executor.shutdown(wait=wait)


# 全局任务队列实例
def _to_mongo_safe(value):
    if value is None or isinstance(value, (str, int, float, bool, datetime, ObjectId)):
        return value

    if isinstance(value, dict):
        return {str(key): _to_mongo_safe(item) for key, item in value.items()}

    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")

    if hasattr(value, "item") and callable(value.item):
        try:
            return _to_mongo_safe(value.item())
        except Exception:
            pass

    if isinstance(value, Iterable):
        return [_to_mongo_safe(item) for item in value]

    return str(value)


task_queue = TaskQueue()
