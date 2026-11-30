#!/usr/bin/env python3
"""Phục hồi có guard cho ca 3 "App SMIOT bị dừng"; SSM document v2 gọi trên EC2.

Chỉ tự làm hai việc: bật app, và dọn đĩa theo luật rồi mới bật. Điều kiện nào không chắc thì dừng.
Dòng cuối là JSON cùng khuôn với tài liệu SSM `SMIOT-GuardedStartApp` mà app đang đọc.
Chỉ dùng thư viện chuẩn, chạy bằng Python hệ thống (venv của app có thể đang hỏng).
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import platform
import re
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

DISK_LIMIT = 85          # từ mức này coi là đầy đĩa (bằng ngưỡng script đang chạy)
DISK_TARGET = 80         # dọn xuống tới đây thì ngừng
KEEP_DAYS = 7            # nhật ký hệ thống mới hơn số ngày này được giữ
EVIDENCE_KEEP_DAYS = 30  # bằng chứng của chính script này cũng phải có hạn, không thì tự nó gây đầy đĩa
INODE_LIMIT = 85         # đĩa còn chỗ nhưng hết số lượng file vẫn là một kiểu đầy riêng
# Đo thật trên EC2 ngày 29/11: app dùng 191 MB (đỉnh từng thấy 205 MB, cgroup tính 257 MB), máy có 1910 MB.
# Đặt cao hơn mức đỉnh một chút; lúc máy khoẻ RAM trống khoảng 948 MB nên không chặn nhầm.
MEM_MIN_AVAILABLE_MB = 300
MAX_ATTEMPTS, ATTEMPT_WINDOW = 2, 3600
CRASH_WINDOW = 1800
STABLE_SECONDS, START_WAIT, VERIFY_WAIT, SAMPLE_MAX_AGE = 30, 30, 90, 180
READY = "NiceGUI ready to go"
SUCCESS = "app_active_http_healthy_mongodb_ping_and_new_fresh_telemetry"

# Dấu hiệu bật lại cũng vô ích hoặc có thể làm hỏng thêm.
FORBIDDEN = (
    ("missing_library", r"ModuleNotFoundError|ImportError|cannot import name"),
    ("code_error", r"SyntaxError|IndentationError|NameError|AttributeError: "),
    ("config_error", r"KeyError: '[A-Z][A-Z0-9_]{3,}'|missing required (env|setting|config)|EnvironmentFile.*(No such|Failed)"
                     r"|InvalidURI|ConfigurationError|Authentication failed"),
    ("out_of_memory", r"MemoryError|Out of memory|oom-kill"),
    ("possible_data_damage", r"InvalidBSON|WiredTiger.*(error|panic)|[Cc]orrupt"),
    ("permission_error", r"PermissionError|Permission denied"),
    ("port_in_use", r"[Aa]ddress already in use"),
    ("too_many_open_files", r"Too many open files|EMFILE"),
)
DEPENDENCIES = {
    "mongod.service": r"ServerSelectionTimeoutError|27017.*(refused|timed out)|(refused|timed out).*27017",
    "mosquitto.service": r"1883.*(refused|timed out)|(refused|timed out).*1883|MQTT.*[Cc]onnection refused",
}
NO_SPACE = r"No space left on device|Errno 28"
# Dòng cần tìm khi lọc cả khoảng đếm lần sập; app ghi rất nhiều nên phần đuôi chỉ phủ vài phút.
IMPORTANT = "|".join(f"(?:{p})" for p in [*(p for _, p in FORBIDDEN), *DEPENDENCIES.values(),
                                          NO_SPACE, READY, "Failed with result"])
TAIL_LINES = 2000
CATEGORIES = ("cache", "app_logs", "system_logs")  # cũng là thứ tự dọn: ít giá trị điều tra trước


@dataclass
class Candidate:
    category: str
    name: str
    size: int
    age: float  # mtime, để dọn bản cũ nhất trước


class Stop(Exception):
    def __init__(self, status: str, detail: str, code: int, note: str = ""):
        super().__init__(detail)
        self.status, self.detail, self.code, self.note = status, detail, code, note


def refuse(detail: str, note: str = "") -> Stop:
    return Stop("refused", detail, 2, note)


def matches(pattern: str, lines: list[tuple[float, str]]) -> list[float]:
    return [when for when, text in lines if re.search(pattern, text)]


def current_run(lines: list[tuple[float, str]]) -> list[tuple[float, str]]:
    """Phần từ lần khởi động thành công gần nhất, để lỗi của lần chạy cũ không bị tính."""
    ready = [i for i, (_, text) in enumerate(lines) if READY in text]
    return lines[ready[-1]:] if ready else lines


def redact(text: str) -> str:
    text = re.sub(r"(mongodb(\+srv)?://)[^@\s/]+@", r"\1***@", text)
    return re.sub(r"(?i)((password|passwd|token|api[_-]?key|secret)\s*[=:]\s*)\S+", r"\1***", text)


def gigabytes(size: float) -> str:
    return f"{size / 1e9:.2f} GB" if size >= 1e8 else f"{size / 1e6:.1f} MB"


class Recovery:
    def __init__(self, host, incident_id: str, dry_run: bool, say=print):
        self.host, self.incident_id, self.dry_run, self.say = host, incident_id, dry_run, say
        self.cause = "unknown"
        self.actions: list[str] = []
        self.disk_before = self.disk_after = None
        self.inode_before = self.inode_after = None
        self.diagnostics: dict = {}

    # ---- cổng 1, 2, 3 ----
    def check_state(self) -> dict:
        unit = self.host.unit()
        if unit["active"] == "active":
            if self.host.http_ok():
                self.cause = "healthy"
                raise Stop("skipped", "app_already_active", 0)
            raise refuse("app_active_but_unhealthy", "App còn chạy nhưng không trả lời: không đụng để giữ bằng chứng.")
        if unit["active"] not in ("inactive", "failed"):
            raise refuse("app_unit_state_" + re.sub(r"\W", "_", unit["active"]))
        return unit

    def check_maintenance(self) -> None:
        reason = self.host.maintenance()
        if reason:
            raise refuse("maintenance_in_progress", reason)

    def check_limits(self, state: dict) -> None:
        if state.get("needs_human"):
            raise refuse("locked_until_human_acknowledges", f"Lượt trước thất bại: {state['needs_human']}")
        attempts = state.get("attempts", [])
        if any(a["incident"] == self.incident_id for a in attempts):
            raise Stop("skipped", "duplicate_incident", 0)
        if sum(self.host.now() - a["at"] < ATTEMPT_WINDOW for a in attempts) >= MAX_ATTEMPTS:
            raise refuse("attempt_limit_reached", f"Đã thử {MAX_ATTEMPTS} lần trong một giờ.")

    # ---- cổng 4, 5 ----
    def collect(self, unit: dict) -> list[tuple[float, str]]:
        lines = self.host.logs()
        if lines is None:
            raise refuse("evidence_unavailable", "Không đọc được nhật ký của app.")
        try:
            self.diagnostics = self.host.diagnostics()
        except Exception as exc:  # chụp hiện trường không được làm hỏng luồng chính
            self.diagnostics = {"error": type(exc).__name__}
        if not self.dry_run:
            record = {"incident": self.incident_id, "at": self.host.now(), "unit": unit,
                      "disk_percent": self.host.disk()[0], "diagnostics": self.diagnostics,
                      "log": [[w, redact(t)] for w, t in lines[-200:]]}
            if not self.host.save_evidence(self.incident_id, record):
                raise refuse("evidence_not_saved", "Chưa lưu được bằng chứng nên không làm gì tiếp.")
        return lines

    def check_forbidden(self, unit: dict, lines) -> None:
        if unit["result"] == "oom-kill":
            raise refuse("forbidden_sign_out_of_memory")
        for name, pattern in FORBIDDEN:
            if matches(pattern, lines):
                raise refuse("forbidden_sign_" + name, "Bật lại không sửa được lỗi này, cần người xử lý.")

    def waiting_dependencies(self, lines) -> list[str]:
        """Dịch vụ mà app thật sự đã phải chờ: có lỗi kết nối, và dịch vụ đó chỉ chạy SAU lỗi đầu tiên."""
        waited = []
        for service, pattern in DEPENDENCIES.items():
            errors = matches(pattern, lines)
            if not errors:
                continue
            since = self.host.service_since(service)
            if since is None:
                raise refuse("dependency_still_down", f"{service} chưa chạy.")
            if since <= min(errors):
                raise refuse("dependency_error_not_explained",
                             f"{service} đã chạy từ trước khi app báo lỗi, nên không phải do chờ.")
            waited.append(service)
        return waited

    # ---- cổng 6: đĩa ----
    def clean_disk(self) -> str:
        percent, used, available = self.host.disk()
        found = self.host.cleanup_candidates(KEEP_DAYS)
        need = used - DISK_TARGET / 100 * (used + available)
        by_category = {c: sum(x.size for x in found if x.category == c) for c in CATEGORIES}
        cause = "disk_full_" + max(by_category, key=by_category.get) if any(by_category.values()) else "disk_full"
        self.cause = cause
        total = sum(by_category.values())
        self.say(f"Đĩa {percent}%. Cần dọn {gigabytes(need)}, được phép dọn tối đa {gigabytes(total)}.")
        if total < need:
            large = ", ".join(f"{n} ({gigabytes(s)})" for n, s in self.host.large_untouchable())
            raise refuse("disk_cleanup_insufficient",
                         "Không xoá gì. " + (f"File lớn script không được đụng: {large}." if large else ""))
        order = sorted(found, key=lambda x: (CATEGORIES.index(x.category), x.age))
        for item in order:
            enough = need <= 0 if self.dry_run else self.host.disk()[0] <= DISK_TARGET
            if enough:
                break
            if self.dry_run:
                self.actions.append(f"would_delete:{item.category}:{item.name}")
                need -= item.size
            elif self.host.remove(item):
                self.actions.append(f"deleted:{item.category}:{item.name}")
        if not self.dry_run:
            self.disk_after = self.host.disk()[0]
            if self.disk_after >= DISK_LIMIT:
                raise refuse("disk_still_full_after_cleanup", f"Còn {self.disk_after}%.")
        return cause

    # ---- cổng 6b: hết inode (đĩa còn chỗ nhưng hết số lượng file) ----
    def clean_inodes(self) -> str:
        """Không tính trước 'cần xoá bao nhiêu' như đầy đĩa (đây là đếm FILE, không phải dung lượng):
        xoá dần theo thứ tự ưu tiên cũ, đo lại % inode sau mỗi file, dừng ngay khi đủ."""
        found = self.host.cleanup_candidates(KEEP_DAYS)
        by_category: dict[str, int] = {c: 0 for c in CATEGORIES}
        for item in found:
            by_category[item.category] += 1  # đếm SỐ FILE -- đây là thứ đang hết, không phải dung lượng
        cause = "inode_full_" + max(by_category, key=by_category.get) if any(by_category.values()) else "inode_full"
        self.cause = cause
        self.say(f"Inode {self.inode_before}%. Có {sum(by_category.values())} file được phép xoá để thử.")
        if not found:
            raise refuse("inode_cleanup_insufficient", "Không có file nào trong danh sách được phép xoá.")
        order = sorted(found, key=lambda x: (CATEGORIES.index(x.category), x.age))
        for item in order:
            if self.dry_run:
                self.actions.append(f"would_delete:{item.category}:{item.name}")
                continue
            now_percent = self.host.inode_percent()
            if now_percent is not None and now_percent <= DISK_TARGET:
                break
            if self.host.remove(item):
                self.actions.append(f"deleted:{item.category}:{item.name}")
        if not self.dry_run:
            self.inode_after = self.host.inode_percent()
            if self.inode_after is not None and self.inode_after >= INODE_LIMIT:
                raise refuse("inode_still_full_after_cleanup", f"Inode còn {self.inode_after}%.")
        return cause

    # ---- chạy ----
    def run(self) -> None:
        with self.host.lock() as locked:
            if not locked:
                raise refuse("another_recovery_is_running")
            self._run()

    def _run(self) -> None:
        unit = self.check_state()
        self.check_maintenance()
        state = self.host.load_state()
        if state is None:
            raise refuse("state_unreadable", "Không đọc được sổ lượt thử.")
        self.check_limits(state)
        history = self.collect(unit)
        lines = current_run(history)
        self.check_forbidden(unit, lines)
        waited = self.waiting_dependencies(lines)

        self.disk_before = self.host.disk()[0]
        disk_was_full = self.disk_before >= DISK_LIMIT
        self.inode_before = self.host.inode_percent()
        inode_was_full = self.inode_before is not None and self.inode_before >= INODE_LIMIT
        disk_explains = disk_was_full or bool(matches(NO_SPACE, lines))
        crashes = len([w for w in matches(r"Failed with result", history) if self.host.now() - w < CRASH_WINDOW])
        if not (disk_explains or inode_was_full or waited):
            if unit["result"] == "start-limit-hit":
                raise refuse("start_limit_cause_unknown", "systemd đã ngừng thử nhưng chưa biết lỗi gốc đã hết chưa.")
            if crashes > 1:
                raise refuse("repeated_crash", f"App sập {crashes} lần trong 30 phút mà chưa rõ lý do.")
        if disk_was_full:
            self.clean_disk()
        elif inode_was_full:
            self.clean_inodes()
        elif unit["result"] == "start-limit-hit":
            self.cause = "start_limit"
        elif waited:
            self.cause = "waiting_dependency"
        elif disk_explains:
            self.cause = "disk_already_freed"
        elif unit["active"] == "inactive" and unit["result"] == "success":
            self.cause = "stopped"
        elif unit["active"] == "failed" and crashes == 1:
            self.cause = "single_crash"
        else:
            raise refuse("cause_unknown")
        self.say(f"Nguyên nhân: {self.cause}")

        # cổng 7, 8: kiểm lại từ đầu sau khi dọn
        unit = self.check_state()
        self.check_maintenance()
        if not self.dry_run and self.host.disk()[0] >= DISK_LIMIT:
            raise refuse("disk_still_full_after_cleanup")
        if not self.dry_run:
            inode_now = self.host.inode_percent()
            if inode_now is not None and inode_now >= INODE_LIMIT:
                raise refuse("inode_still_full_after_cleanup", f"Inode còn {inode_now}%.")
        for service in DEPENDENCIES:
            if self.host.service_since(service) is None:
                raise refuse("dependency_not_active", f"{service} chưa chạy.")
        if self.host.mongo_latest_ms() is None:
            raise refuse("mongodb_readback_failed")
        mem_available = (self.diagnostics.get("mem") or {}).get("available_mb")
        if mem_available is not None and mem_available < MEM_MIN_AVAILABLE_MB:
            raise refuse("insufficient_memory_to_start",
                        f"RAM còn trống {mem_available} MB, dưới mức {MEM_MIN_AVAILABLE_MB} MB cần để chạy app.")
        if self.dry_run:
            raise Stop("would_start", "guards_passed", 0)

        # cổng 9: ghi lượt thử trước khi bật, bật đúng một lần
        state.setdefault("attempts", []).append({"incident": self.incident_id, "at": self.host.now()})
        state["attempts"] = state["attempts"][-50:]
        if not self.host.save_state(state):
            raise refuse("attempt_not_recorded")
        try:
            if unit["active"] == "failed":
                self.host.reset_failed()
                self.actions.append("reset_failed")
            started_ms = int(self.host.now() * 1000)
            self.actions.append("start")
            if not self.host.start():
                raise Stop("action_failed", "systemctl_start_failed", 3)
            self.verify(started_ms)
        except Stop as stop:
            if stop.code:  # cổng 10: thất bại thì khoá, chờ người
                state["needs_human"] = stop.detail
                self.host.save_state(state)
            raise
        except Exception:
            state["needs_human"] = "internal_error_after_start"
            self.host.save_state(state)
            raise

    def healthy_now(self, restarts: int) -> bool:
        unit = self.host.unit()
        return unit["active"] == "active" and unit["restarts"] == restarts and self.host.http_ok()

    def verify(self, started_ms: int) -> None:
        restarts = self.host.unit()["restarts"]
        deadline = self.host.now() + START_WAIT
        while not self.healthy_now(restarts):
            if self.host.now() >= deadline:
                raise Stop("verification_failed", "app_or_login_health_check_failed", 4)
            self.host.sleep(2)
        stable_until = self.host.now() + STABLE_SECONDS
        while self.host.now() < stable_until:
            self.host.sleep(5)
            if not self.healthy_now(restarts):
                raise Stop("verification_failed", "app_not_stable_after_start", 4)
        deadline = self.host.now() + VERIFY_WAIT
        while True:
            latest = self.host.mongo_latest_ms()  # đã bỏ mẫu lấp giả lập
            if latest is not None and latest > started_ms and \
                    0 <= self.host.now() * 1000 - latest <= SAMPLE_MAX_AGE * 1000:
                break
            if self.host.now() >= deadline:
                raise Stop("verification_failed", "no_new_fresh_mongodb_telemetry_within_90_seconds", 5)
            self.host.sleep(5)
        if not self.healthy_now(restarts):
            raise Stop("verification_failed", "app_not_stable_after_start", 4)
        raise Stop("recovered", SUCCESS, 0)


def execute(host, incident_id: str, dry_run: bool, say=print) -> tuple[int, dict]:
    recovery = Recovery(host, incident_id, dry_run, say)
    try:
        recovery.run()
        stop = Stop("refused", "internal_error", 2)
    except Stop as caught:
        stop = caught
    except Exception as exc:  # lỗi bất ngờ: không đoán, báo người
        started = "start" in recovery.actions
        stop = Stop("action_failed" if started else "refused", "internal_error", 3 if started else 2,
                    type(exc).__name__)
    if stop.note:
        say(stop.note)
    try:  # dọn dẹp bằng chứng cũ của chính script: không liên quan tới ca này, không được đổi kết quả
        old_evidence_removed = host.cleanup_old_evidence(EVIDENCE_KEEP_DAYS)
    except Exception:
        old_evidence_removed = None
    result = {"event": "smiot.guarded_recovery", "incident_id": incident_id, "status": stop.status,
              "detail": stop.detail, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(host.now())),
              "cause": recovery.cause, "actions": recovery.actions[:20], "action_count": len(recovery.actions),
              "disk_before": recovery.disk_before, "disk_after": recovery.disk_after,
              "inode_before": recovery.inode_before, "inode_after": recovery.inode_after, "note": stop.note[:300],
              "diagnostics": summarize_diagnostics(recovery.diagnostics), "old_evidence_removed": old_evidence_removed}
    return stop.code, result


def summarize_diagnostics(full: dict) -> dict:
    """Bản gọn của chụp hiện trường, đủ nhỏ để nằm trong dòng JSON cho SSM/Datadog đọc lại."""
    if not isinstance(full, dict) or full.get("error"):
        return {"error": (full or {}).get("error", "no_diagnostics")}
    mem, cpu = full.get("mem") or {}, full.get("cpu") or {}
    disks = (full.get("disks") or [])[:5]
    files = (full.get("top_files") or [])[:5]
    kill, fd, host = full.get("kill") or {}, full.get("fd") or {}, full.get("host") or {}
    return {
        "mem_total_mb": mem.get("total_mb"), "mem_free_mb": mem.get("available_mb"),
        "swap_used_mb": mem.get("swap_used_mb"),
        "load1": cpu.get("load1"), "cpu_count": cpu.get("count"),
        "disks": [{"mount": d.get("mount"), "percent": d.get("percent"), "inode_percent": d.get("inode_percent")}
                  for d in disks],
        "fd_percent": fd.get("percent"), "service_limit_nofile": fd.get("service_limit_nofile"),
        "uptime_hours": host.get("uptime_hours"), "kernel_version": host.get("kernel_version"),
        "top_files": [{"path": f.get("path"), "mb": f.get("mb")} for f in files],
        "exec_main_code": kill.get("exec_main_code"), "exec_main_status": kill.get("exec_main_status"),
        "oom_kill_seen": kill.get("oom_kill_seen"), "kernel_errors_seen": host.get("kernel_errors_seen"),
    }


# ---------------------------------------------------------------- máy Linux thật

@dataclass
class Paths:
    app_logs: str = "/opt/smiot/logs"
    syslog_dir: str = "/var/log"
    journal_dir: str = "/var/log/journal"
    apt_cache: str = "/var/cache/apt/archives"
    apt_locks: tuple = ("/var/lib/dpkg/lock-frontend", "/var/lib/dpkg/lock", "/var/cache/apt/archives/lock")
    state_dir: str = "/var/lib/smiot/recovery"
    lock_file: str = "/var/lock/smiot-guarded-recovery.lock"
    maintenance_flags: tuple = ("/etc/smiot/maintenance", "/run/smiot-deploy.lock")
    disk_path: str = "/"
    watched_large: tuple = ("/var/log/mongodb/mongod.log", "/var/log/syslog", "/var/log/syslog.1")
    app_python: str = "/opt/smiot/.venv/bin/python"
    app_env: str = "/etc/smiot/app.env"
    health_url: str = "http://127.0.0.1:8080/login"


APP_LOG_BACKUP = re.compile(r"^(system\.log|error\.log|access\.log|incident_events\.jsonl)\.[2-9]$")  # giữ file đang ghi và bản .1
SYSLOG_BACKUP = re.compile(r"^syslog\.\d+\.gz$")
ARCHIVED_JOURNAL = re.compile(r"^.+@.+\.journal~?$")

MONGO_PROBE = """
import os, sys
from dotenv import load_dotenv
from pymongo import MongoClient
load_dotenv(sys.argv[1])
client = MongoClient(os.environ['MONGODB_URI'], appname='smiot-recovery-verifier', serverSelectionTimeoutMS=5000)
db = client[os.getenv('MONGODB_DATABASE', 'smiot')]
client.admin.command('ping')
row = db.telemetry.find_one({'source.demo_seed_version': {'$exists': False}}, {'timestamp': 1}, sort=[('timestamp', -1)])
print(int(row['timestamp'].timestamp() * 1000) if row else 0)
"""


def run_command(command: list[str], timeout: float = 30) -> tuple[int, str]:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""
    return done.returncode, done.stdout


class LinuxHost:
    def __init__(self, paths: Paths | None = None, run=run_command):
        self.paths, self.run = paths or Paths(), run

    now = staticmethod(time.time)
    sleep = staticmethod(time.sleep)

    @contextlib.contextmanager
    def lock(self):
        import fcntl

        Path(self.paths.lock_file).parent.mkdir(parents=True, exist_ok=True)
        with open(self.paths.lock_file, "w") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                yield False
                return
            yield True

    def _show(self, unit: str, *names: str) -> dict:
        code, out = self.run(["systemctl", "show", unit, "-p", ",".join(names), "--timestamp=unix"])
        if code:
            raise OSError("systemctl show failed")
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    def unit(self) -> dict:
        data = self._show("smiot.service", "ActiveState", "Result", "NRestarts")
        return {"active": data["ActiveState"], "result": data.get("Result", ""),
                "restarts": int(data.get("NRestarts") or 0)}

    def service_since(self, name: str) -> float | None:
        data = self._show(name, "ActiveState", "ActiveEnterTimestamp")
        stamp = (data.get("ActiveEnterTimestamp") or "").lstrip("@")
        return float(stamp) if data.get("ActiveState") == "active" and stamp else None

    def _journal(self, *options: str) -> list[tuple[float, str]] | None:
        code, out = self.run(["journalctl", "-u", "smiot.service", *options, "-o", "short-unix", "--no-pager"])
        if code and not ("--grep" in options and code == 1 and not out.strip()):  # lọc không ra dòng nào: mã 1
            return None
        lines: list[tuple[float, str]] = []
        for raw in out.splitlines():
            stamp, _, text = raw.partition(" ")
            try:
                when = float(stamp)
            except ValueError:
                continue
            lines.append((when, text))
        return lines

    def logs(self) -> list[tuple[float, str]] | None:
        """Phần đuôi (quanh lúc app chết) cộng các dòng quan trọng trong cả khoảng đếm lần sập."""
        tail = self._journal("--since", "-6h", "-n", str(TAIL_LINES))
        marked = self._journal("--since", f"-{CRASH_WINDOW // 60 + 1}min", "--grep", IMPORTANT,
                               "--case-sensitive=true")
        if tail is None or marked is None:
            return None
        return sorted(set(tail) | set(marked), key=lambda line: line[0])

    def http_ok(self) -> bool:
        try:
            with urllib.request.urlopen(self.paths.health_url, timeout=3) as response:
                return 200 <= response.status < 400
        except Exception:
            return False

    def maintenance(self) -> str | None:
        for flag in self.paths.maintenance_flags:
            if os.path.exists(flag):
                return f"Có cờ bảo trì/triển khai: {flag}"
        return None

    def disk(self) -> tuple[int, int, int]:
        stats = os.statvfs(self.paths.disk_path)
        used = (stats.f_blocks - stats.f_bfree) * stats.f_frsize
        available = stats.f_bavail * stats.f_frsize
        return math.ceil(100 * used / (used + available)), used, available

    @staticmethod
    def _files(directory: str, pattern: re.Pattern) -> list[tuple[str, os.stat_result]]:
        try:
            with os.scandir(directory) as entries:
                return [(e.path, e.stat(follow_symlinks=False)) for e in entries
                        if pattern.match(e.name) and e.is_file(follow_symlinks=False)]
        except FileNotFoundError:
            return []

    @contextlib.contextmanager
    def _apt_free(self):
        """Giữ khoá của apt/dpkg; không lấy được nghĩa là đang có tiến trình cài đặt."""
        import fcntl

        handles = []
        try:
            for path in self.paths.apt_locks:
                if os.path.exists(path):
                    handle = open(path, "r+")
                    handles.append(handle)
                    fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            free = False
        else:
            free = True
        try:
            yield free
        finally:
            for handle in handles:
                handle.close()

    def cleanup_candidates(self, keep_days: int) -> list[Candidate]:
        found: list[Candidate] = []
        with self._apt_free() as free:
            if free:
                found += [Candidate("cache", p, s.st_size, s.st_mtime)
                          for p, s in self._files(self.paths.apt_cache, re.compile(r"^.+\.deb$"))]
        found += [Candidate("app_logs", p, s.st_size, s.st_mtime)
                  for p, s in self._files(self.paths.app_logs, APP_LOG_BACKUP)]
        limit = self.now() - keep_days * 86400
        found += [Candidate("system_logs", p, s.st_size, s.st_mtime)
                  for p, s in self._files(self.paths.syslog_dir, SYSLOG_BACKUP) if s.st_mtime < limit]
        old = []
        for directory, _, _ in os.walk(self.paths.journal_dir):
            old += [s for _, s in self._files(directory, ARCHIVED_JOURNAL) if s.st_mtime < limit]
        if old:  # journal chỉ dọn được cả nhóm bằng lệnh của chính nó
            found.append(Candidate("system_logs", "journal_older_than_%dd" % keep_days,
                                   sum(s.st_size for s in old), min(s.st_mtime for s in old)))
        return found

    def remove(self, item: Candidate) -> bool:
        if item.name.startswith("journal_older_than_"):
            code, _ = self.run(["journalctl", f"--vacuum-time={KEEP_DAYS}d"], 60)
            return code == 0
        allowed = {"cache": (self.paths.apt_cache, re.compile(r"^.+\.deb$")),
                   "app_logs": (self.paths.app_logs, APP_LOG_BACKUP),
                   "system_logs": (self.paths.syslog_dir, SYSLOG_BACKUP)}[item.category]
        path = Path(item.name)
        if path.parent != Path(allowed[0]) or not allowed[1].match(path.name) or path.is_symlink() or not path.is_file():
            return False
        if item.category == "cache":
            with self._apt_free() as free:
                if not free:
                    return False
                path.unlink()
            return True
        path.unlink()
        return True

    def large_untouchable(self) -> list[tuple[str, int]]:
        sizes = [(p, os.path.getsize(p)) for p in self.paths.watched_large if os.path.isfile(p)]
        return sorted((x for x in sizes if x[1] > 50_000_000), key=lambda x: -x[1])[:3]

    def mongo_latest_ms(self) -> int | None:
        code, out = self.run([self.paths.app_python, "-c", MONGO_PROBE, self.paths.app_env], 15)
        try:
            return int(out.strip().splitlines()[-1]) if code == 0 else None
        except (ValueError, IndexError):
            return None

    def _meminfo(self) -> dict:
        try:
            raw = Path("/proc/meminfo").read_text(encoding="utf-8")
        except OSError:
            return {}
        kb = {}
        for line in raw.splitlines():
            name, _, rest = line.partition(":")
            try:
                kb[name] = int(rest.strip().split()[0])
            except (ValueError, IndexError):
                continue
        return {"total_mb": round(kb.get("MemTotal", 0) / 1024),
                "available_mb": round(kb.get("MemAvailable", kb.get("MemFree", 0)) / 1024),
                "swap_total_mb": round(kb.get("SwapTotal", 0) / 1024),
                "swap_used_mb": round((kb.get("SwapTotal", 0) - kb.get("SwapFree", 0)) / 1024)}

    def _cpu(self) -> dict:
        try:
            load1, load5, load15 = os.getloadavg()
        except OSError:
            load1 = load5 = load15 = None
        return {"load1": round(load1, 2) if load1 is not None else None,
                "load5": round(load5, 2) if load5 is not None else None,
                "load15": round(load15, 2) if load15 is not None else None,
                "count": os.cpu_count()}

    def _disks(self) -> list[dict]:
        code, out = self.run(["df", "-P"], 10)
        if code:
            return []
        disks = []
        for row in out.splitlines()[1:]:
            parts = row.split()
            if len(parts) < 6 or not parts[4].rstrip("%").isdigit():
                continue
            disks.append({"filesystem": parts[0], "mount": parts[5], "percent": int(parts[4].rstrip("%")),
                          "available_mb": round(int(parts[3]) / 1024)})
        by_mount = {d["mount"]: d for d in disks}
        icode, iout = self.run(["df", "-i", "-P"], 10)
        if not icode:
            for row in iout.splitlines()[1:]:
                parts = row.split()
                if len(parts) >= 6 and parts[4].rstrip("%").isdigit() and parts[5] in by_mount:
                    by_mount[parts[5]]["inode_percent"] = int(parts[4].rstrip("%"))
        return sorted(disks, key=lambda d: -d["percent"])

    def inode_percent(self) -> int | None:
        """% inode của đúng ổ script đang theo dõi (paths.disk_path), không phải ổ có % cao nhất."""
        for d in self._disks():
            if d.get("mount") == self.paths.disk_path:
                return d.get("inode_percent")
        return None

    def _fd_usage(self) -> dict:
        """Đĩa còn chỗ nhưng có thể đã hết số file được phép mở cùng lúc (khác lỗi hết đĩa)."""
        try:
            allocated, _, limit = Path("/proc/sys/fs/file-nr").read_text(encoding="utf-8").split()
            allocated, limit = int(allocated), int(limit)
        except (OSError, ValueError):
            return {}
        nofile = self._show("smiot.service", "LimitNOFILE").get("LimitNOFILE")
        return {"allocated": allocated, "max": limit,
                "percent": round(100 * allocated / limit, 1) if limit else None,
                "service_limit_nofile": nofile if nofile and nofile != "infinity" else None}

    def _host_facts(self) -> dict:
        try:
            uptime_s = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
        except (OSError, ValueError, IndexError):
            uptime_s = None
        kcode, kout = self.run(["journalctl", "-k", "--since", "-20min", "-p", "err", "--no-pager"], 15)
        return {"uptime_hours": round(uptime_s / 3600, 1) if uptime_s is not None else None,
                "kernel_version": platform.release(),
                "kernel_errors_seen": kcode == 0 and bool(kout.strip())}

    def _top_files(self, roots: tuple[str, ...] = ("/var/log", "/opt/smiot", "/var/lib"), limit: int = 8,
                  min_mb: int = 20) -> list[dict]:
        found: list[dict] = []
        for root in roots:
            code, out = self.run(["find", root, "-xdev", "-type", "f", "-size", f"+{min_mb}M",
                                  "-printf", "%s\t%p\n"], 20)
            if code:
                continue
            for line in out.splitlines():
                size, _, path = line.partition("\t")
                try:
                    found.append({"path": path, "mb": round(int(size) / 1e6)})
                except ValueError:
                    continue
        return sorted(found, key=lambda f: -f["mb"])[:limit]

    def _kill_info(self) -> dict:
        data = self._show("smiot.service", "ExecMainCode", "ExecMainStatus")
        code, out = self.run(["journalctl", "-k", "--since", "-20min", "--grep",
                              "oom-kill|Out of memory|invoked oom-killer", "--case-sensitive=false",
                              "--no-pager"], 15)
        return {"exec_main_code": data.get("ExecMainCode") or None,
                "exec_main_status": data.get("ExecMainStatus") or None,
                "oom_kill_seen": code == 0 and bool(out.strip())}

    def diagnostics(self) -> dict:
        """Chụp hiện trường: RAM, CPU, từng ổ đĩa (dung lượng và inode), số file đang mở, máy đã chạy bao lâu,
        file lớn, dấu hiệu bị kill. Chỉ đọc, không đụng gì."""
        return {"mem": self._meminfo(), "cpu": self._cpu(), "disks": self._disks(), "fd": self._fd_usage(),
                "host": self._host_facts(), "top_files": self._top_files(), "kill": self._kill_info()}

    def reset_failed(self) -> None:
        self.run(["systemctl", "reset-failed", "smiot.service"])

    def start(self) -> bool:
        return self.run(["systemctl", "start", "smiot.service"], 60)[0] == 0

    def _write(self, path: Path, data: dict) -> bool:
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.chmod(temp, 0o640)
            os.replace(temp, path)
            return True
        except OSError:
            return False

    def load_state(self) -> dict | None:
        path = Path(self.paths.state_dir) / "state.json"
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def save_state(self, state: dict) -> bool:
        return self._write(Path(self.paths.state_dir) / "state.json", state)

    def save_evidence(self, incident_id: str, record: dict) -> bool:
        name = hashlib.sha256(incident_id.encode()).hexdigest()[:24]
        return self._write(Path(self.paths.state_dir) / "evidence" / f"{name}.json", record)

    def cleanup_old_evidence(self, keep_days: int) -> int:
        """Bằng chứng của chính script này cũng là file trên đĩa: dọn bản cũ để không tự gây đầy đĩa lần sau.

        Chỉ xoá đúng thư mục bằng chứng, đúng tên file script tự đặt (mã băm 24 ký tự + .json), và chỉ
        file cũ hơn hạn giữ. Không đụng bằng chứng của lần vừa ghi (luôn mới nhất).
        """
        directory = Path(self.paths.state_dir) / "evidence"
        limit = self.now() - keep_days * 86400
        removed = 0
        for path, stat in self._files(str(directory), re.compile(r"^[0-9a-f]{24}\.json$")):
            if stat.st_mtime < limit:
                try:
                    Path(path).unlink()
                    removed += 1
                except OSError:
                    continue
        return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--incident-id", default="manual")
    parser.add_argument("--dry-run", choices=("true", "false"), default="true")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,100}", args.incident_id):
        print(json.dumps({"event": "smiot.guarded_recovery", "incident_id": "invalid", "status": "refused",
                          "detail": "invalid_incident_id"}))
        return 2
    code, result = execute(LinuxHost(), args.incident_id, args.dry_run == "true")
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), flush=True)
    return code


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
