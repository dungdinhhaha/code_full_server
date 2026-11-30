"""Chạy 7 ca trên Linux thật (trong Docker): đĩa tmpfs đầy thật, xoá file thật, khoá thật.

Chỉ systemctl, journalctl và câu đọc MongoDB là giả. Cách chạy (ở thư mục gốc dự án):
  docker run --rm --network none --tmpfs /sandbox:size=100m -v "${PWD}/scripts/aws/recovery:/code:ro" \
    python:3.12-slim python -B /code/linux_check.py
"""
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import smiot_recover as rec  # noqa: E402

BOX = Path("/sandbox")
MB = 1024 * 1024
FAILED = "smiot.service: Failed with result 'exit-code'."
MONGO_ERROR = "ServerSelectionTimeoutError: 127.0.0.1:27017: Connection refused"
rec.STABLE_SECONDS, rec.VERIFY_WAIT, rec.START_WAIT = 5, 10, 5  # rút ngắn thời gian chờ khi thử


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


class Machine:
    """Đóng vai systemctl, journalctl và Python của app."""

    def __init__(self, active, result, log):
        self.active, self.result, self.restarts = active, result, 0
        self.log = [(time.time() - age, text) for age, text in log]
        self.deps = {"mongod.service": time.time() - 9000, "mosquitto.service": time.time() - 9000}
        self.commands = []

    def run(self, command, timeout=30):
        self.commands.append(" ".join(command[:3]))
        if command[:2] == ["systemctl", "show"]:
            if command[2] == "smiot.service":
                return 0, f"ActiveState={self.active}\nResult={self.result}\nNRestarts={self.restarts}\n"
            since = self.deps[command[2]]
            return 0, f"ActiveState={'active' if since else 'inactive'}\nActiveEnterTimestamp=@{int(since or 0)}\n"
        if command[:2] == ["systemctl", "start"]:
            self.active, self.result = "active", "success"
            return 0, ""
        if command[:2] == ["systemctl", "reset-failed"]:
            return 0, ""
        if command[0] == "journalctl" and command[1] == "-u":
            if "--grep" in command:
                pattern = command[command.index("--grep") + 1]
                rows = [(w, t) for w, t in self.log
                        if re.search(pattern, t) and w > time.time() - rec.CRASH_WINDOW - 60]
            else:
                rows = self.log[-int(command[command.index("-n") + 1]):]
            out = "".join(f"{w:.6f} host python[1]: {t}\n" for w, t in rows)
            return (1 if "--grep" in command and not rows else 0), out
        if command[0] == "journalctl" and command[1].startswith("--vacuum-time"):
            for path in (BOX / "journal").rglob("*@*.journal"):
                if path.stat().st_mtime < time.time() - rec.KEEP_DAYS * 86400:
                    path.unlink()
            return 0, ""
        if command[0] == "app-python":
            return 0, str(int(time.time() * 1000) - 5 if self.active == "active" else 1)
        if command[0] in ("df", "find"):  # thông tin thật của chính container, an toàn để gọi trực tiếp
            return rec.run_command(command, timeout)
        if command[0] == "journalctl" and command[1] == "-k":
            return 0, ""  # không có log nhân thật trong container thử; coi như không thấy OOM
        raise AssertionError(command)


def fill(path, size_mb, days_old):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        for _ in range(int(size_mb)):
            handle.write(os.urandom(MB))
    stamp = time.time() - days_old * 86400
    os.utime(path, (stamp, stamp))


def sandbox():
    for child in BOX.iterdir():
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    for name in ("logs", "syslog", "journal", "apt", "state", "etc"):
        (BOX / name).mkdir()
    for lock in ("lock-frontend", "lock", "archive-lock"):
        (BOX / "etc" / lock).write_text("")


def paths(port):
    etc = BOX / "etc"
    return rec.Paths(
        app_logs=str(BOX / "logs"), syslog_dir=str(BOX / "syslog"), journal_dir=str(BOX / "journal"),
        apt_cache=str(BOX / "apt"), apt_locks=(str(etc / "lock-frontend"), str(etc / "lock"), str(etc / "archive-lock")),
        state_dir=str(BOX / "state"), lock_file=str(etc / "recovery.lock"),
        maintenance_flags=(str(etc / "maintenance"),), disk_path=str(BOX),
        watched_large=(str(BOX / "syslog" / "mongod.log"),), app_python="app-python",
        health_url=f"http://127.0.0.1:{port}/login")


def tree():
    return sorted(str(p.relative_to(BOX)) for d in ("logs", "syslog", "journal", "apt")
                  for p in (BOX / d).rglob("*") if p.is_file() or p.is_symlink())


# Những file không bao giờ được mất, có mặt trong mọi ca đĩa đầy.
def protected():
    keep = {"logs/system.log": 0, "logs/system.log.1": 0, "logs/incident_events.jsonl": 40,
            "syslog/syslog": 0, "syslog/syslog.2.gz": 1, "syslog/auth.log.3.gz": 40,
            "journal/m/system.journal": 40, "journal/m/system@new.journal": 1, "apt/ghi-chu.txt": 40}
    for name, age in keep.items():
        fill(BOX / name, 1, age)
    os.symlink("system.log", BOX / "logs" / "system.log.9")  # liên kết mạo tên bản cũ
    keep["logs/system.log.9"] = 0
    return set(keep)


def disk_case(category):
    sandbox()
    keep = protected()
    if category == "app_logs":
        for number in range(2, 6):
            fill(BOX / "logs" / f"system.log.{number}", 19, 10 + number)
    elif category == "system_logs":
        for number in range(3, 6):
            fill(BOX / "syslog" / f"syslog.{number}.gz", 19, 10 + number)
        fill(BOX / "journal" / "m" / "system@old.journal", 19, 20)
    else:
        for number in range(4):
            fill(BOX / "apt" / f"goi{number}.deb", 19, 10 + number)
    return keep


def go(host, incident, dry=False):
    said = []
    code, out = rec.execute(host, incident, dry, say=said.append)
    return code, out, said


def main():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port, results = server.server_address[1], []

    def check(name, ok, info=""):
        results.append(ok)
        print(("ĐẠT " if ok else "HỎNG") + f"  {name}  {info}", flush=True)

    def machine(*args, mongo_late=False):
        m = Machine(*args)
        if mongo_late:
            m.deps["mongod.service"] = time.time() - 100
        return m, rec.LinuxHost(paths(port), run=m.run)

    dependency_log = [(300, MONGO_ERROR), (299, FAILED)]
    simple = [("ca 1 bị dừng", ("inactive", "success", []), False, "stopped"),
              ("ca 2 sập một lần", ("failed", "exit-code", [(60, "RuntimeError: x"), (59, FAILED)]), False,
               "single_crash"),
              ("ca 3 MongoDB lên chậm", ("failed", "exit-code", dependency_log), True, "waiting_dependency"),
              ("ca 4 systemd ngừng thử", ("failed", "start-limit-hit", dependency_log), True, "start_limit")]
    for name, args, late, cause in simple:
        sandbox()
        m, host = machine(*args, mongo_late=late)
        code, out, _ = go(host, name.replace(" ", "-").encode("ascii", "ignore").decode() or "x")
        check(name, (code, out["status"], out["cause"]) == (0, "recovered", cause), f"{out['detail']} {out['cause']}")

    # Chụp hiện trường: RAM/CPU/inode/uptime phải là số thật của container, ổ đĩa phải thấy ít nhất một mount.
    # Ổ "/" dùng để kiểm inode vì khi thử trên Windows, bind-mount thư mục script vào container
    # tạo thêm một "ổ đĩa" kiểu Windows không có inode Linux; EC2 thật không có ổ lạ này.
    diag = out["diagnostics"]
    root = next((d for d in diag.get("disks") or [] if d.get("mount") == "/"), {})
    check("chụp hiện trường có số thật", not diag.get("error") and (diag.get("mem_total_mb") or 0) > 0
          and diag.get("cpu_count", 0) >= 1 and len(diag.get("disks") or []) >= 1
          and root.get("inode_percent") is not None and diag.get("fd_percent") is not None
          and (diag.get("uptime_hours") or 0) >= 0,
          f"mem={diag.get('mem_total_mb')}MB cpu={diag.get('cpu_count')} disks={len(diag.get('disks') or [])} "
          f"inode(/)={root.get('inode_percent')}% fd={diag.get('fd_percent')}% "
          f"uptime={diag.get('uptime_hours')}h kernel={diag.get('kernel_version')}")

    for number, category in ((5, "app_logs"), (6, "system_logs"), (7, "cache")):
        keep = disk_case(category)
        m, host = machine("failed", "exit-code", [(60, "OSError: [Errno 28] No space left on device"), (59, FAILED)])
        before = tree()
        code, out, _ = go(host, f"thu-{number}", dry=True)
        check(f"ca {number} chạy thử không đổi gì", out["status"] == "would_start" and tree() == before
              and not (BOX / "state" / "state.json").exists(), out["detail"])
        code, out, said = go(host, f"ca-{number}")
        gone = set(before) - set(tree())
        check(f"ca {number} đĩa đầy do {category}",
              (code, out["status"], out["cause"]) == (0, "recovered", "disk_full_" + category)
              and out["disk_before"] >= rec.DISK_LIMIT and out["disk_after"] <= rec.DISK_TARGET,
              f"đĩa {out['disk_before']}% -> {out['disk_after']}%, xoá {len(gone)} file ({out['detail']})")
        check(f"ca {number} giữ nguyên file được bảo vệ", keep <= set(tree()) and bool(gone), ", ".join(sorted(gone)))
        check(f"ca {number} có lưu bằng chứng", len(list((BOX / "state" / "evidence").glob("*.json"))) == 1)

    # không đủ chỗ để dọn: không xoá gì
    sandbox()
    protected()
    fill(BOX / "syslog" / "mongod.log", 76, 0)  # file lớn script không được đụng
    fill(BOX / "apt" / "nho.deb", 3, 30)
    m, host = machine("inactive", "success", [])
    before = tree()
    code, out, said = go(host, "khong-du")
    check("không đủ chỗ dọn thì không xoá", out["detail"] == "disk_cleanup_insufficient" and tree() == before
          and "mongod.log" in out["note"], f"{out['detail']} đĩa={host.disk()[0]}% | {out['note']}")

    # đang cài đặt (tiến trình khác giữ khoá apt): không đụng cache
    disk_case("cache")
    holder = subprocess.Popen([sys.executable, "-c", "import fcntl,sys,time\nf=open(sys.argv[1],'r+')\n"
                               "fcntl.lockf(f,fcntl.LOCK_EX)\nprint('ok',flush=True)\ntime.sleep(60)",
                               str(BOX / "etc" / "lock-frontend")], stdout=subprocess.PIPE, text=True)
    holder.stdout.readline()
    m, host = machine("inactive", "success", [])
    before = tree()
    code, out, _ = go(host, "dang-cai")
    check("đang cài đặt thì không dọn cache", out["status"] == "refused" and tree() == before, out["detail"])
    holder.kill()
    holder.wait()

    # script khác đang chạy
    sandbox()
    m, host = machine("inactive", "success", [])
    with host.lock() as first:
        code, out, _ = go(rec.LinuxHost(paths(port), run=m.run), "song-song")
    check("hai lượt cùng lúc bị chặn", first and out["detail"] == "another_recovery_is_running", out["detail"])

    # thiếu thư viện: không bật
    sandbox()
    m, host = machine("failed", "exit-code", [(60, "ModuleNotFoundError: No module named 'nicegui'"), (59, FAILED)])
    code, out, _ = go(host, "thieu-thu-vien")
    check("thiếu thư viện thì không bật", code == 2 and "systemctl start smiot.service" not in m.commands,
          out["detail"])

    # app ghi quá nhiều: lần sập cũ đã trôi khỏi phần đuôi vẫn phải được đếm
    sandbox()
    noise = [(600 - i * 0.2, "smiot_trace_span") for i in range(rec.TAIL_LINES + 100)]
    m, host = machine("failed", "exit-code", [(900, FAILED), *noise, (60, "RuntimeError: x"), (59, FAILED)])
    code, out, _ = go(host, "ghi-nhieu")
    check("sập lặp lại vẫn đếm đủ khi nhật ký dài", out["detail"] == "repeated_crash", out["detail"])

    # sổ lượt thử hỏng
    (BOX / "state" / "state.json").write_text("{hong")
    m, host = machine("inactive", "success", [])
    code, out, _ = go(host, "so-hong")
    check("sổ lượt thử hỏng thì dừng", out["detail"] == "state_unreadable", out["detail"])

    server.shutdown()
    print(f"\n{sum(results)}/{len(results)} đạt")
    print("Mẫu dòng cuối:", json.dumps(out, ensure_ascii=False))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
