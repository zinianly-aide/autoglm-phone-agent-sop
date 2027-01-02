import sys
import time

import pytest
from fastapi.testclient import TestClient

import autoglm_service as svc


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(svc, "AUTOGLM_HOME", str(tmp_path))
    monkeypatch.setattr(svc, "API_TOKEN", "")
    svc.manager.tasks.clear()
    with TestClient(svc.app) as c:
        yield c


def wait_status(client, task_id, statuses, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = client.get(f"/tasks/{task_id}").json()
        if body["status"] in statuses:
            return body
        time.sleep(0.02)
    raise AssertionError(f"task {task_id} never reached {statuses}: {body}")


def test_task_succeeds_and_health_answers_while_running(client, monkeypatch):
    monkeypatch.setattr(
        svc, "build_command",
        lambda ins: [sys.executable, "-c", "import time; time.sleep(0.4); print('done')"],
    )
    created = client.post("/tasks", json={"instruction": "打开设置"})
    assert created.status_code == 202
    task_id = created.json()["task_id"]
    # 任务运行期间健康检查必须应答（旧版同步 /run 会堵住）
    assert client.get("/health").json()["active_tasks"] >= 1
    body = wait_status(client, task_id, {"succeeded"})
    assert "done" in body["stdout_tail"]
    assert body["duration"] >= 0.4


def test_second_task_queues_behind_first(client, monkeypatch):
    monkeypatch.setattr(
        svc, "build_command",
        lambda ins: [sys.executable, "-c", "import time; time.sleep(0.3)"],
    )
    first = client.post("/tasks", json={"instruction": "a"}).json()["task_id"]
    second = client.post("/tasks", json={"instruction": "b"}).json()["task_id"]
    assert client.get(f"/tasks/{second}").json()["status"] == "queued"
    wait_status(client, first, {"succeeded"})
    wait_status(client, second, {"succeeded"})


def test_cancel_running_task(client, monkeypatch):
    monkeypatch.setattr(
        svc, "build_command",
        lambda ins: [sys.executable, "-c", "import time; time.sleep(30)"],
    )
    task_id = client.post("/tasks", json={"instruction": "慢任务"}).json()["task_id"]
    wait_status(client, task_id, {"running"})
    body = client.post(f"/tasks/{task_id}/cancel").json()
    assert body["status"] == "cancelled"


def test_cancel_queued_task(client, monkeypatch):
    monkeypatch.setattr(
        svc, "build_command",
        lambda ins: [sys.executable, "-c", "import time; time.sleep(0.5)"],
    )
    client.post("/tasks", json={"instruction": "a"})
    second = client.post("/tasks", json={"instruction": "b"}).json()["task_id"]
    body = client.post(f"/tasks/{second}/cancel").json()
    assert body["status"] == "cancelled"


def test_failed_task_and_legacy_run(client, monkeypatch):
    monkeypatch.setattr(
        svc, "build_command",
        lambda ins: [sys.executable, "-c", "import sys; print('boom', file=sys.stderr); sys.exit(3)"],
    )
    body = client.post("/run", json={"instruction": "x"}).json()
    assert body["success"] is False
    assert body["status"] == "failed"
    assert "boom" in body["stderr_tail"]


def test_token_required_when_configured(client, monkeypatch):
    monkeypatch.setattr(svc, "API_TOKEN", "secret")
    assert client.post("/tasks", json={"instruction": "x"}).status_code == 401
    assert client.get("/health").status_code == 200


# --- Codex review on PR #2: repeated cancel + pipe draining ---

IGNORE_SIGTERM = (
    "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    "print('ready', flush=True); time.sleep(30)"
)
IGNORE_SIGTERM_AND_SPEW = (
    "import signal, sys; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    "[print('x' * 4096, flush=True) or True for _ in iter(int, 1)]"
)


def test_double_cancel_still_reaps_sigterm_ignoring_process(monkeypatch, tmp_path):
    """第二次取消不能打断终止流程：锁释放前子进程必须真的退出。"""
    import asyncio

    monkeypatch.setattr(svc, "AUTOGLM_HOME", str(tmp_path))
    monkeypatch.setattr(svc, "TERMINATE_GRACE", 1)
    monkeypatch.setattr(svc, "build_command", lambda ins: [sys.executable, "-c", IGNORE_SIGTERM])

    async def scenario():
        mgr = svc.TaskManager()
        task = mgr.submit("慢任务")
        for _ in range(200):
            if task.status == "running" and task._proc is not None:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(1)  # 等子进程装好 SIGTERM 忽略处理器
        # 第一次取消进入终止宽限期后，第二次取消再到达
        async def second_cancel():
            await asyncio.sleep(0.5)
            await mgr.cancel(task)
        await asyncio.wait_for(
            asyncio.gather(mgr.cancel(task), second_cancel()), timeout=20
        )
        return task

    task = asyncio.run(scenario())
    assert task.status == "cancelled"
    assert task._proc.returncode is not None, "子进程还没退出就释放了设备锁"


def test_timeout_with_continuous_output_does_not_deadlock(client, monkeypatch):
    """超时终止期间必须继续排空管道，否则任务和设备锁会永久卡住。"""
    monkeypatch.setattr(svc, "AUTOGLM_TIMEOUT", 1)
    monkeypatch.setattr(svc, "TERMINATE_GRACE", 1)
    monkeypatch.setattr(
        svc, "build_command",
        lambda ins: [sys.executable, "-c", IGNORE_SIGTERM_AND_SPEW],
    )
    task_id = client.post("/tasks", json={"instruction": "刷屏任务"}).json()["task_id"]
    body = wait_status(client, task_id, {"timed_out"}, timeout=20)
    assert body["status"] == "timed_out"
    # 锁已释放：下一个任务能跑完
    monkeypatch.setattr(svc, "build_command", lambda ins: [sys.executable, "-c", "print('ok')"])
    second = client.post("/tasks", json={"instruction": "b"}).json()["task_id"]
    wait_status(client, second, {"succeeded"}, timeout=10)
