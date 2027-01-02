#!/usr/bin/env python3
"""
AutoGLM HTTP Service

异步任务接口（推荐）：
  POST /tasks              提交任务，立即返回 task_id
  GET  /tasks/{task_id}    查询状态 / 结果
  POST /tasks/{task_id}/cancel  取消排队中或运行中的任务
  GET  /tasks              最近任务列表

兼容接口：
  POST /run                同步等待结果（内部仍走异步任务，不阻塞事件循环）
  GET  /health             健康检查（任务运行期间也应答）

设计要点：
- 单设备串行执行：同一时间只有一个任务真正操控手机，其余排队，
  避免两个指令抢同一台设备。
- 取消与超时都会真正终止子进程，而不是只改状态。
- 可选鉴权：设置 AUTOGLM_API_TOKEN 后，/tasks 与 /run 需带
  X-API-Token 头；未设置时保持本机零配置可用（服务默认只绑 127.0.0.1）。
"""
import asyncio
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

import uvicorn
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

app = FastAPI(title="AutoGLM Phone Agent Service")

# 配置全部来自环境变量，避免把个人设备地址写死在代码里。
ANDROID_SERIAL = os.environ.get("ANDROID_SERIAL", "")
if ANDROID_SERIAL:
    os.environ["ANDROID_SERIAL"] = ANDROID_SERIAL
AUTOGLM_HOME = os.environ.get("AUTOGLM_HOME", os.path.expanduser("~/code/Open-AutoGLM"))
AUTOGLM_BASE_URL = os.environ.get("AUTOGLM_BASE_URL", "http://127.0.0.1:8081/v1")
AUTOGLM_MODEL = os.environ.get("AUTOGLM_MODEL", "autoglm-phone-9b")
AUTOGLM_TIMEOUT = int(os.environ.get("AUTOGLM_TIMEOUT", "300"))
SERVICE_PORT = int(os.environ.get("AUTOGLM_SERVICE_PORT", "9001"))
API_TOKEN = os.environ.get("AUTOGLM_API_TOKEN", "")
MAX_STORED_TASKS = int(os.environ.get("AUTOGLM_MAX_STORED_TASKS", "100"))
TERMINATE_GRACE = float(os.environ.get("AUTOGLM_TERMINATE_GRACE", "5"))
TAIL_CHARS = 2000
TAIL_BYTES = 65536


def build_command(instruction: str) -> list[str]:
    """子进程命令。抽成函数便于测试时替换为假命令。"""
    return [
        "./venv/bin/python",
        "main.py",
        "--base-url", AUTOGLM_BASE_URL,
        "--model", AUTOGLM_MODEL,
        instruction,
    ]


@dataclass
class Task:
    id: str
    instruction: str
    status: str = "queued"  # queued|running|succeeded|failed|cancelled|timed_out
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    returncode: Optional[int] = None
    stdout_tail: Optional[str] = None
    stderr_tail: Optional[str] = None
    error: Optional[str] = None
    _proc: Optional[asyncio.subprocess.Process] = field(default=None, repr=False)
    _runner: Optional[asyncio.Task] = field(default=None, repr=False)
    _cancel_requested: bool = field(default=False, repr=False)
    _done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    @property
    def duration(self) -> Optional[float]:
        if self.started_at is None:
            return None
        end = self.finished_at if self.finished_at is not None else time.time()
        return round(end - self.started_at, 3)

    def public(self) -> dict:
        return {
            "task_id": self.id,
            "instruction": self.instruction,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration": self.duration,
            "returncode": self.returncode,
            "stdout_tail": self.stdout_tail,
            "stderr_tail": self.stderr_tail,
            "error": self.error,
        }


class TaskManager:
    """单设备串行任务队列。"""

    def __init__(self) -> None:
        self.tasks: dict[str, Task] = {}
        self._device_lock: Optional[asyncio.Lock] = None
        self._lock_loop: Optional[asyncio.AbstractEventLoop] = None

    def _get_lock(self) -> asyncio.Lock:
        # 锁绑定到当前事件循环；进程重启/测试换循环时重建，避免跨循环报错。
        loop = asyncio.get_running_loop()
        if self._device_lock is None or self._lock_loop is not loop:
            self._device_lock = asyncio.Lock()
            self._lock_loop = loop
        return self._device_lock

    def submit(self, instruction: str) -> Task:
        task = Task(id=uuid.uuid4().hex[:12], instruction=instruction)
        self.tasks[task.id] = task
        self._prune()
        task._runner = asyncio.create_task(self._run(task))
        return task

    def _prune(self) -> None:
        finished = [t for t in self.tasks.values() if t._done.is_set()]
        excess = len(self.tasks) - MAX_STORED_TASKS
        for task in finished[:max(excess, 0)]:
            self.tasks.pop(task.id, None)

    async def _run(self, task: Task) -> None:
        try:
            async with self._get_lock():
                if task.status == "cancelled":
                    return
                task.status = "running"
                task.started_at = time.time()
                try:
                    task._proc = await asyncio.create_subprocess_exec(
                        *build_command(task.instruction),
                        cwd=AUTOGLM_HOME,
                        env=os.environ.copy(),
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                except Exception as exc:  # 启动失败（如 venv 不存在）
                    task.status = "failed"
                    task.error = str(exc)
                    return
                # stdout/stderr 由独立任务持续排空（只保留尾部），终止子进程
                # 期间也不停。否则子进程刷屏填满管道后，kill 完 wait 也回不来，
                # 任务和设备锁会永久卡住。
                stdout_buf, stderr_buf = bytearray(), bytearray()
                drains = [
                    asyncio.create_task(self._drain(task._proc.stdout, stdout_buf)),
                    asyncio.create_task(self._drain(task._proc.stderr, stderr_buf)),
                ]
                outcome = None
                try:
                    await asyncio.wait_for(task._proc.wait(), timeout=AUTOGLM_TIMEOUT)
                except asyncio.TimeoutError:
                    outcome = "timed_out"
                    await self._terminate_shielded(task)
                except asyncio.CancelledError:
                    outcome = "cancelled"
                    # shield：重复取消不能打断终止/回收，否则锁释放时
                    # 子进程可能还活着，下一个任务会和它抢同一台手机。
                    await self._terminate_shielded(task)
                await self._join_drains(drains)
                task.returncode = task._proc.returncode
                task.stdout_tail = bytes(stdout_buf).decode(errors="replace")[-TAIL_CHARS:] or None
                task.stderr_tail = bytes(stderr_buf).decode(errors="replace")[-TAIL_CHARS:] or None
                if outcome == "timed_out" and not task._cancel_requested:
                    task.status = "timed_out"
                    task.error = f"Command timed out after {AUTOGLM_TIMEOUT} seconds"
                elif outcome is not None or task._cancel_requested:
                    task.status = "cancelled"
                    raise asyncio.CancelledError
                else:
                    task.status = "succeeded" if task.returncode == 0 else "failed"
        except asyncio.CancelledError:
            if task.status not in ("cancelled",):
                task.status = "cancelled"
        finally:
            if task.finished_at is None and task.status not in ("queued", "running"):
                task.finished_at = time.time()
            task._done.set()

    @staticmethod
    async def _drain(stream: Optional[asyncio.StreamReader], buf: bytearray) -> None:
        if stream is None:
            return
        while True:
            chunk = await stream.read(8192)
            if not chunk:
                return
            buf += chunk
            del buf[:-TAIL_BYTES]

    @staticmethod
    async def _join_drains(drains: list[asyncio.Task]) -> None:
        # 子进程退出后管道应到 EOF；若孙进程还握着管道，超时就放弃排空，
        # 不能让它拖住设备锁。
        try:
            await asyncio.wait_for(
                asyncio.shield(asyncio.gather(*drains, return_exceptions=True)),
                timeout=TERMINATE_GRACE,
            )
        except asyncio.TimeoutError:
            for drain in drains:
                drain.cancel()

    async def _terminate_shielded(self, task: Task) -> None:
        """终止并回收子进程；期间到达的重复取消只记下，不打断回收。"""
        terminating = asyncio.create_task(self._terminate(task))
        while not terminating.done():
            try:
                await asyncio.shield(terminating)
            except asyncio.CancelledError:
                task._cancel_requested = True
                continue

    @staticmethod
    async def _terminate(task: Task) -> None:
        proc = task._proc
        if proc is None or proc.returncode is not None:
            return
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=TERMINATE_GRACE)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()

    async def cancel(self, task: Task) -> Task:
        if task._done.is_set():
            return task
        if task._cancel_requested:
            # 幂等：取消已在进行中，只等它收尾，不再 cancel runner，
            # 免得打断子进程的终止/回收。
            await task._done.wait()
            return task
        task._cancel_requested = True
        if task.status == "queued":
            task.status = "cancelled"
            task.finished_at = time.time()
            if task._runner is not None:
                task._runner.cancel()
            task._done.set()
            return task
        # running：取消 runner，_run 里会终止子进程
        if task._runner is not None:
            task._runner.cancel()
            try:
                await task._runner
            except asyncio.CancelledError:
                pass
        return task

manager = TaskManager()


class RunRequest(BaseModel):
    instruction: str


def require_token(x_api_token: Optional[str]) -> None:
    if API_TOKEN and x_api_token != API_TOKEN:
        raise HTTPException(status_code=401, detail="invalid or missing X-API-Token")


@app.post("/tasks", status_code=202)
async def create_task(request: RunRequest, x_api_token: Optional[str] = Header(default=None)):
    require_token(x_api_token)
    if not request.instruction.strip():
        raise HTTPException(status_code=422, detail="instruction must not be empty")
    return manager.submit(request.instruction).public()


@app.get("/tasks")
async def list_tasks(x_api_token: Optional[str] = Header(default=None)):
    require_token(x_api_token)
    tasks = sorted(manager.tasks.values(), key=lambda t: t.created_at, reverse=True)
    return [t.public() for t in tasks]


@app.get("/tasks/{task_id}")
async def get_task(task_id: str, x_api_token: Optional[str] = Header(default=None)):
    require_token(x_api_token)
    task = manager.tasks.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return task.public()


@app.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, x_api_token: Optional[str] = Header(default=None)):
    require_token(x_api_token)
    task = manager.tasks.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    await manager.cancel(task)
    return task.public()


@app.post("/run")
async def run_agent(request: RunRequest, x_api_token: Optional[str] = Header(default=None)):
    """兼容旧接口：提交任务并等它完成，但不阻塞事件循环。"""
    require_token(x_api_token)
    task = manager.submit(request.instruction)
    await task._done.wait()
    return {
        "success": task.status == "succeeded",
        "stdout_tail": task.stdout_tail,
        "stderr_tail": task.stderr_tail or task.error,
        "duration": task.duration or 0.0,
        "task_id": task.id,
        "status": task.status,
    }


@app.get("/health")
async def health():
    active = sum(1 for t in manager.tasks.values() if t.status in ("queued", "running"))
    return {"status": "ok", "service": "AutoGLM Phone Agent", "active_tasks": active}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=SERVICE_PORT, log_level="info")
