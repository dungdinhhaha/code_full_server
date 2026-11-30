"""MD3. Chạy mã phân tích trong container Docker bị khoá chặt.

CHƯA nối làm công cụ cho model. Không tự tải image (--pull never). Không có đường chạy mã trên máy chủ.
Docker không phải ranh giới tuyệt đối; đừng chạy mã của người lạ với cấu hình này ở môi trường quan trọng.

Mã nhận biến `data` (bản xuất bằng chứng) và in kết quả ra stdout.
"""
from __future__ import annotations

import json
import subprocess
import uuid

IMAGE = "python:3.12-slim"
MAX_OUTPUT = 20_000
MAX_INPUT = 200_000
BOOT = ("import sys,json\np=json.loads(sys.stdin.read())\n"
        "exec(compile(p['code'],'sandbox','exec'),{'data':p['data']})")


class SandboxUnavailable(RuntimeError):
    pass


def docker_command(name: str, image: str = IMAGE) -> list[str]:
    return ["docker", "run", "--rm", "-i", "--name", name, "--pull", "never",
            "--network", "none", "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
            "--memory", "256m", "--memory-swap", "256m", "--cpus", "0.5", "--pids-limit", "64",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "65534:65534",
            image, "python", "-I", "-c", BOOT]


def image_present(image: str = IMAGE) -> bool:
    try:
        return subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def run_code(code: str, data, timeout: float = 10.0, image: str = IMAGE) -> dict:
    payload = json.dumps({"code": code, "data": data}, ensure_ascii=False, default=str)
    if len(payload) > MAX_INPUT:
        return {"status": "denied", "reason": "du_lieu_qua_lon", "stdout": "", "stderr": ""}
    if not image_present(image):
        raise SandboxUnavailable(f"chưa có image {image}")
    name = f"smiot-sbx-{uuid.uuid4().hex[:10]}"
    try:
        done = subprocess.run(docker_command(name, image), input=payload.encode(), capture_output=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "kill", name], capture_output=True, timeout=20)
        return {"status": "timeout", "reason": f"qua {timeout} giay", "stdout": "", "stderr": ""}
    return {"status": "ok" if done.returncode == 0 else "error", "reason": f"exit {done.returncode}",
            "stdout": done.stdout[:MAX_OUTPUT].decode("utf-8", "replace"),
            "stderr": done.stderr[:2000].decode("utf-8", "replace")}
