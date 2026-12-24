#!/usr/bin/env python3
"""
AutoGLM HTTP Service
暴露 /run 接口供 OpenClaw 调用
"""
import subprocess
import time
import os
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Optional
import uvicorn

app = FastAPI(title="AutoGLM Phone Agent Service")

# 配置全部来自环境变量，避免把个人设备地址写死在代码里。
# ANDROID_SERIAL 示例：<手机局域网IP>:<adb端口> 或 USB 设备序列号；留空则用 adb 默认设备。
ANDROID_SERIAL = os.environ.get("ANDROID_SERIAL", "")
if ANDROID_SERIAL:
    os.environ["ANDROID_SERIAL"] = ANDROID_SERIAL
AUTOGLM_HOME = os.environ.get("AUTOGLM_HOME", os.path.expanduser("~/code/Open-AutoGLM"))
AUTOGLM_BASE_URL = os.environ.get("AUTOGLM_BASE_URL", "http://127.0.0.1:8081/v1")
AUTOGLM_MODEL = os.environ.get("AUTOGLM_MODEL", "autoglm-phone-9b")
AUTOGLM_TIMEOUT = int(os.environ.get("AUTOGLM_TIMEOUT", "300"))
SERVICE_PORT = int(os.environ.get("AUTOGLM_SERVICE_PORT", "9001"))


class RunRequest(BaseModel):
    instruction: str


class RunResponse(BaseModel):
    success: bool
    stdout_tail: Optional[str] = None
    stderr_tail: Optional[str] = None
    duration: float


@app.post("/run", response_model=RunResponse)
async def run_agent(request: RunRequest):
    """
    执行 AutoGLM Phone Agent

    Args:
        instruction: 自然语言手机操作指令

    Returns:
        success: 是否成功
        stdout_tail: 标准输出（末尾部分）
        stderr_tail: 标准输出（末尾部分）
        duration: 执行耗时（秒）
    """
    start_time = time.time()

    cmd = [
        "./venv/bin/python",
        "main.py",
        "--base-url", AUTOGLM_BASE_URL,
        "--model", AUTOGLM_MODEL,
        request.instruction
    ]

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=AUTOGLM_TIMEOUT,
            cwd=AUTOGLM_HOME,
            env=os.environ.copy()
        )

        duration = time.time() - start_time
        success = result.returncode == 0

        return RunResponse(
            success=success,
            stdout_tail=result.stdout[-2000:] if result.stdout else None,
            stderr_tail=result.stderr[-2000:] if result.stderr else None,
            duration=duration
        )

    except subprocess.TimeoutExpired:
        duration = time.time() - start_time
        return RunResponse(
            success=False,
            stderr_tail=f"Command timed out after {AUTOGLM_TIMEOUT} seconds",
            duration=duration
        )
    except Exception as e:
        duration = time.time() - start_time
        return RunResponse(
            success=False,
            stderr_tail=str(e),
            duration=duration
        )


@app.get("/health")
async def health():
    return {"status": "ok", "service": "AutoGLM Phone Agent"}


if __name__ == "__main__":
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=SERVICE_PORT,
        log_level="info"
    )
