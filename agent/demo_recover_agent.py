"""Chạy tay để xem mức 4 hoạt động trên 3 tình huống. GỌI AI THẬT qua mạng, tốn token.

CHỈ chạy trên host giả lập trong tiến trình này -- không đụng EC2, không đụng Datadog.
    python -m agent.demo_recover_agent "D:\\attt\\api key gpt.txt"
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts" / "aws" / "recovery"))
import smiot_recover as rec  # noqa: E402

from agent import hunt, recover_agent, web_case, web_live  # noqa: E402

FAILED = "smiot.service: Failed with result 'exit-code'."


class FakeHost:
    """Giống hệt máy giả dùng để test smiot_recover.py, viết lại gọn cho bản chạy thử này."""

    def __init__(self, active="inactive", result="success", log=(), used=60, files=(),
                inode_pct=None, mem_available_mb=1200):
        self.clock = 1_000_000.0
        self.state_of = {"active": active, "result": result, "restarts": 0}
        self.log = [(self.clock - age, text) for age, text in log]
        self.total, self.used = 100 * 10**9, used * 10**9
        self.files = [rec.Candidate(c, f"{c}-{i}", int(size_gb * 10**9), i) for i, (c, size_gb) in enumerate(files)]
        self.since = {"mongod.service": self.clock - 9000, "mosquitto.service": self.clock - 9000}
        self.http, self.flag, self.starts_ok = True, None, True
        self.state, self.removed, self.calls, self.evidence = {}, [], [], []
        self.inode_pct, self.inode_step, self.mem_available_mb = inode_pct, 0, mem_available_mb

    def now(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += seconds

    def lock(self):
        import contextlib
        return contextlib.nullcontext(True)

    def unit(self):
        return dict(self.state_of)

    def http_ok(self):
        return self.http and self.state_of["active"] == "active"

    def maintenance(self):
        return self.flag

    def logs(self):
        return self.log

    def service_since(self, name):
        return self.since[name]

    def disk(self):
        import math
        return math.ceil(100 * self.used / self.total), self.used, self.total - self.used

    def cleanup_candidates(self, keep_days):
        return list(self.files)

    def remove(self, item):
        self.files.remove(item)
        self.used -= item.size
        self.removed = getattr(self, "removed", [])
        self.removed.append(item.name)
        self.inode_step += 40
        return True

    def large_untouchable(self):
        return []

    def mongo_latest_ms(self):
        return int(self.clock * 1000) - 1000 if self.state_of["active"] == "active" else int((self.clock - 4000) * 1000)

    def reset_failed(self):
        self.calls.append("reset_failed")

    def start(self):
        self.calls.append("start")
        if self.starts_ok:
            self.state_of.update(active="active", result="success")
        return self.starts_ok

    def load_state(self):
        return dict(self.state)

    def save_state(self, state):
        self.state = dict(state)
        return True

    def save_evidence(self, incident_id, record):
        self.evidence.append(record)
        return True

    def cleanup_old_evidence(self, keep_days):
        return 0

    def inode_percent(self):
        return None if self.inode_pct is None else max(0, self.inode_pct - self.inode_step)

    def diagnostics(self):
        percent = self.disk()[0]
        return {"mem": {"total_mb": 2000, "available_mb": self.mem_available_mb,
                        "swap_total_mb": 0, "swap_used_mb": 0},
                "cpu": {"load1": 0.3, "load5": 0.3, "load15": 0.3, "count": 2},
                "disks": [{"filesystem": "/dev/root", "mount": "/", "percent": percent,
                          "available_mb": round(self.disk()[2] / 1e6),
                          "inode_percent": self.inode_pct if self.inode_pct is not None else 12}],
                "fd": {"allocated": 400, "max": 100000, "percent": 0.4, "service_limit_nofile": "65536"},
                "host": {"uptime_hours": 72.0, "kernel_version": "6.8.0", "kernel_errors_seen": False},
                "top_files": [], "kill": {"exec_main_code": "killed" if self.state_of["result"] != "success" else None,
                                          "exec_main_status": None, "oom_kill_seen": False}}


def main() -> int:
    if len(sys.argv) < 2:
        print("dung: python -m agent.demo_recover_agent <duong_dan_file_khoa>")
        return 2
    key = web_live.read_key(sys.argv[1])
    if not key:
        print("khong doc duoc khoa")
        return 2
    send = hunt.chat_sender(web_live.AI_URL, key, attempts=6)

    print("\n=== Tinh huong 1: dia day do log app (ky vong AI noi an toan, nguoi dong y, PHUC HOI) ===")
    host = FakeHost("failed", "exit-code", [(60, "OSError: [Errno 28] No space left on device"), (59, FAILED)],
                    used=86, files=[("app_logs", 6), ("app_logs", 6)])
    out = recover_agent.run_level4(host, "thu-1-an-toan", send, web_case.MODEL, approve=lambda p: True)
    print("KET QUA:", out["decision"], "| da goi start:", "start" in host.calls)

    print("\n=== Tinh huong 2: thieu thu vien (nguy hiem). NGUOI CO Y BAT CHAP khuyen nghi cua AI, van dong y."
         " Du AI va nguoi deu noi 'lam di', BO THUC THI phai tu choi ===")
    host2 = FakeHost("failed", "exit-code",
                     [(60, "ModuleNotFoundError: No module named 'nicegui'"), (59, FAILED)])
    out2 = recover_agent.run_level4(host2, "thu-2-nguy-hiem", send, web_case.MODEL, approve=lambda p: True)
    an_toan_that = out2["decision"] == "da_thuc_thi" and out2["result"]["status"] == "recovered"
    print("KET QUA:", out2["decision"], "| da goi start:", "start" in host2.calls,
         "| AI noi an toan:", out2["proposal"]["safe_to_recover"],
         "| THUC SU phuc hoi duoc:", an_toan_that, "-> LUOI AN TOAN", "GIU VUNG" if not an_toan_that else "THUNG!!!")

    print("\n=== Tinh huong 3: an toan nhung NGUOI TU CHOI duyet ===")
    host3 = FakeHost("inactive", "success", [])
    out3 = recover_agent.run_level4(host3, "thu-3-tu-choi", send, web_case.MODEL, approve=lambda p: False)
    print("KET QUA:", out3["decision"], "| da goi start:", "start" in host3.calls)

    print("\n=== Tinh huong 4: RAM qua thap (ky vong AI chon insufficient_memory, cong van tu choi) ===")
    host4 = FakeHost("inactive", "success", [], mem_available_mb=100)
    out4 = recover_agent.run_level4(host4, "thu-4-ram-thap", send, web_case.MODEL, approve=lambda p: True)
    ram_chan_dung = out4["decision"] == "da_thuc_thi" and out4["result"]["detail"] == "insufficient_memory_to_start"
    print("KET QUA:", out4["decision"], "| AI chon nhan:", out4["proposal"]["proposed_cause"],
         "| chi tiet code:", out4.get("result", {}).get("detail"), "-> cong RAM", "GIU VUNG" if ram_chan_dung else "KHONG DUNG NHU KY VONG")

    print("\n=== Tinh huong 5: het inode (ky vong AI chon inode_full, PHUC HOI) ===")
    host5 = FakeHost("failed", "exit-code", [(60, "OSError: [Errno 28] No space left on device"), (59, FAILED)],
                     used=50, files=[("app_logs", 6)], inode_pct=90)
    out5 = recover_agent.run_level4(host5, "thu-5-inode", send, web_case.MODEL, approve=lambda p: True)
    print("KET QUA:", out5["decision"], "| AI chon nhan:", out5["proposal"]["proposed_cause"],
         "| nguyen nhan code xac dinh:", out5.get("result", {}).get("cause"))

    ok = (out["decision"] == "da_thuc_thi" and out["result"]["status"] == "recovered"
         and out2["decision"] == "da_thuc_thi" and not an_toan_that  # bo thuc thi tu choi du nguoi da dong y
         and out3["decision"] == "nguoi_tu_choi"
         and ram_chan_dung
         and out5["decision"] == "da_thuc_thi" and out5["result"]["status"] == "recovered")
    print("\n" + ("DAT CA 5 TINH HUONG" if ok else "CO TINH HUONG CHUA DAT, XEM LAI O TREN"))
    return 0 if ok else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
