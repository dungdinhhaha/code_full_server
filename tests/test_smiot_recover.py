"""Script phục hồi ca 3 trên máy giả: 7 ca được tự làm và các ca phải dừng. Không chạm máy thật."""
import contextlib
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path

from service.w3_recovery_verification import parse_guard_result

PATH = Path(__file__).resolve().parents[1] / "scripts" / "aws" / "recovery" / "smiot_recover.py"
spec = importlib.util.spec_from_file_location("smiot_recover", PATH)
rec = importlib.util.module_from_spec(spec)
sys.modules["smiot_recover"] = rec
spec.loader.exec_module(rec)

RUN_ID = "11111111-2222-3333-4444-555555555555"
GB = 10 ** 9
FAILED = "smiot.service: Failed with result 'exit-code'."
MONGO_ERROR = "pymongo.errors.ServerSelectionTimeoutError: 127.0.0.1:27017: [Errno 111] Connection refused"


class FakeHost:
    def __init__(self, active="inactive", result="success", log=(), used=60, files=(),
                inode_pct=None, mem_available_mb=500):
        self.clock = 1_000_000.0
        self.state_of = {"active": active, "result": result, "restarts": 0}
        self.log = [(self.clock - age, text) for age, text in log]
        self.total, self.used = 100 * GB, used * GB
        self.files = [rec.Candidate(c, f"{c}-{i}", int(size * GB), i) for i, (c, size) in enumerate(files)]
        self.since = {"mongod.service": self.clock - 9000, "mosquitto.service": self.clock - 9000}
        self.http, self.fresh, self.flag, self.starts_ok, self.free_lock = True, True, None, True, True
        self.crash_after = None
        self.state, self.removed, self.calls, self.evidence = {}, [], [], []
        self.inode_pct, self.inode_step, self.mem_available_mb = inode_pct, 0, mem_available_mb

    def now(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += seconds
        if self.crash_after is not None and self.clock >= self.crash_after:
            self.state_of.update(active="failed", restarts=1)

    @contextlib.contextmanager
    def lock(self):
        yield self.free_lock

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
        return -(-100 * self.used // self.total), self.used, self.total - self.used

    def cleanup_candidates(self, keep_days):
        return list(self.files)

    def remove(self, item):
        self.files.remove(item)
        self.used -= item.size
        self.removed.append(item.name)
        self.inode_step += 40  # giả lập: mỗi file xoá giảm đáng kể % inode
        return True

    def inode_percent(self):
        return None if self.inode_pct is None else max(0, self.inode_pct - self.inode_step)

    def large_untouchable(self):
        return [("/var/log/mongodb/mongod.log", 2_300_000_000)]

    def mongo_latest_ms(self):
        if self.state_of["active"] == "active" and self.fresh:
            return int(self.clock * 1000) - 1000
        return int((self.clock - 4000) * 1000)

    def reset_failed(self):
        self.calls.append("reset_failed")

    def start(self):
        self.calls.append("start")
        if self.starts_ok:
            self.state_of.update(active="active", result="success")
        return self.starts_ok

    def load_state(self):
        return json.loads(json.dumps(self.state))

    def save_state(self, state):
        self.state = json.loads(json.dumps(state))
        return True

    def save_evidence(self, incident_id, record):
        self.evidence.append(record)
        return True

    def cleanup_old_evidence(self, keep_days):
        return 0

    def diagnostics(self):
        return {"mem": {"total_mb": 2000, "available_mb": self.mem_available_mb,
                       "swap_total_mb": 0, "swap_used_mb": 0},
                "cpu": {"load1": 0.1, "load5": 0.1, "load15": 0.1, "count": 2},
                "disks": [{"filesystem": "/dev/root", "mount": "/", "percent": 60, "available_mb": 1000,
                          "inode_percent": 10}],
                "fd": {"allocated": 500, "max": 100000, "percent": 0.5, "service_limit_nofile": "65536"},
                "host": {"uptime_hours": 10.0, "kernel_version": "6.1.0", "kernel_errors_seen": False},
                "top_files": [], "kill": {"exec_main_code": None, "exec_main_status": None, "oom_kill_seen": False}}


def go(host, dry=False, incident=RUN_ID):
    code, out = rec.execute(host, incident, dry, say=lambda *_: None)
    return code, out


def dependency_host(**extra):
    host = FakeHost("failed", extra.pop("result", "exit-code"), log=[(300, MONGO_ERROR), (299, FAILED)], **extra)
    host.since["mongod.service"] = host.clock - 100  # MongoDB lên SAU khi app báo lỗi
    return host


def seven():
    """(tên, máy giả, nguyên nhân mong đợi)"""
    disk = lambda category: FakeHost("failed", "exit-code", [(60, "OSError: [Errno 28] No space left on device"),
                                                            (59, FAILED)], used=90, files=[(category, 6), (category, 6)])
    return [
        ("1 bị dừng nhầm", FakeHost(), "stopped"),
        ("2 sập một lần", FakeHost("failed", "exit-code", [(60, "RuntimeError: loop closed"), (59, FAILED)]),
         "single_crash"),
        ("3 MongoDB lên chậm", dependency_host(), "waiting_dependency"),
        ("4 systemd ngừng thử", dependency_host(result="start-limit-hit"), "start_limit"),
        ("5 log app đầy đĩa", disk("app_logs"), "disk_full_app_logs"),
        ("6 nhật ký hệ thống đầy đĩa", disk("system_logs"), "disk_full_system_logs"),
        ("7 cache đầy đĩa", disk("cache"), "disk_full_cache"),
    ]


class SevenCases(unittest.TestCase):
    def test_all_seven_recover_and_the_app_can_read_the_result(self):
        for name, host, cause in seven():
            with self.subTest(name):
                code, out = go(host)
                self.assertEqual((code, out["status"], out["detail"], out["cause"]),
                                 (0, "recovered", rec.SUCCESS, cause), out)
                self.assertEqual(host.calls.count("start"), 1)
                self.assertEqual("reset_failed" in host.calls, name[0] in "234567")
                read = parse_guard_result("nhiều dòng\n" + json.dumps(out), expected_run_id=RUN_ID)
                self.assertEqual(read["status"], "recovery_action_verified")

    def test_disk_cases_stop_deleting_at_the_target(self):
        for name, host, _ in seven()[4:]:
            with self.subTest(name):
                go(host)
                self.assertEqual(len(host.removed), 2)
                self.assertLessEqual(host.disk()[0], rec.DISK_TARGET)
        host = FakeHost(used=86, files=[("app_logs", 6), ("app_logs", 6), ("app_logs", 6)])
        go(host)
        self.assertEqual(len(host.removed), 1)

    def test_less_valuable_files_are_removed_first(self):
        host = FakeHost(used=86, files=[("system_logs", 8), ("app_logs", 4), ("cache", 4)])
        go(host)
        self.assertEqual(host.removed, ["cache-2", "app_logs-1"])

    def test_dry_run_changes_nothing(self):
        for name, host, cause in seven():
            with self.subTest(name):
                code, out = go(host, dry=True)
                self.assertEqual((code, out["status"], out["detail"], out["cause"]),
                                 (0, "would_start", "guards_passed", cause), out)
                self.assertEqual((host.calls, host.removed, host.state, host.evidence), ([], [], {}, []))


class MustNotStart(unittest.TestCase):
    def blocked(self, host, detail, code=2, status="refused"):
        got_code, out = go(host)
        self.assertEqual((got_code, out["status"], out["detail"]), (code, status, detail), out)
        self.assertNotIn("start", host.calls)
        self.assertEqual(host.removed, [])
        read = parse_guard_result(json.dumps(out), expected_run_id=RUN_ID)
        self.assertEqual(read["status"], "not_verified")

    def test_forbidden_signs(self):
        for text, name in (("ModuleNotFoundError: No module named 'nicegui'", "missing_library"),
                           ("SyntaxError: invalid syntax", "code_error"),
                           ("KeyError: 'MONGODB_URI'", "config_error"),
                           ("MemoryError", "out_of_memory"),
                           ("bson.errors.InvalidBSON: bad", "possible_data_damage"),
                           ("PermissionError: [Errno 13]", "permission_error"),
                           ("[Errno 98] address already in use", "port_in_use")):
            with self.subTest(name):
                self.blocked(FakeHost("failed", "exit-code", [(60, text), (59, FAILED)]), "forbidden_sign_" + name)

    def test_oom_kill_reported_by_systemd(self):
        self.blocked(FakeHost("failed", "oom-kill"), "forbidden_sign_out_of_memory")

    def test_forbidden_sign_wins_over_cleanup(self):
        host = FakeHost("failed", "exit-code", [(60, "ImportError: x")], used=95, files=[("cache", 20)])
        self.blocked(host, "forbidden_sign_missing_library")

    def test_old_error_before_a_good_start_is_ignored(self):
        host = FakeHost(log=[(900, "ImportError: cu"), (800, rec.READY + " on http://127.0.0.1:8080")])
        self.assertEqual(go(host)[1]["status"], "recovered")

    def test_crash_loop_is_counted_across_good_starts(self):
        log = [(900, FAILED), (800, rec.READY), (700, "RuntimeError: x"), (699, FAILED)]
        self.blocked(FakeHost("failed", "exit-code", log), "repeated_crash")

    def test_dependency(self):
        host = dependency_host()
        host.since["mongod.service"] = None
        self.blocked(host, "dependency_still_down")
        host = dependency_host()
        host.since["mongod.service"] = host.clock - 9000
        self.blocked(host, "dependency_error_not_explained")
        host = FakeHost()
        host.since["mosquitto.service"] = None
        self.blocked(host, "dependency_not_active")

    def test_start_limit_without_a_known_cause(self):
        self.blocked(FakeHost("failed", "start-limit-hit", [(60, "RuntimeError: x")]), "start_limit_cause_unknown")

    def test_not_enough_to_free_deletes_nothing(self):
        host = FakeHost(used=95, files=[("app_logs", 0.05), ("cache", 1)])
        self.blocked(host, "disk_cleanup_insufficient")
        self.assertIn("mongod.log", go(host, incident="khac")[1]["note"])

    def test_maintenance_running_app_and_lock(self):
        host = FakeHost()
        host.flag = "dang bao tri"
        self.blocked(host, "maintenance_in_progress")
        host = FakeHost("active")
        host.http = False
        self.blocked(host, "app_active_but_unhealthy")
        host = FakeHost()
        host.free_lock = False
        self.blocked(host, "another_recovery_is_running")
        self.blocked(FakeHost("activating"), "app_unit_state_activating")

    def test_healthy_app_is_left_alone(self):
        host = FakeHost("active")
        code, out = go(host)
        self.assertEqual((code, host.calls), (0, []))
        self.assertEqual(parse_guard_result(json.dumps(out), expected_run_id=RUN_ID)["status"], "already_healthy")

    def test_missing_evidence_or_state(self):
        host = FakeHost()
        host.log = None
        self.blocked(host, "evidence_unavailable")
        host = FakeHost()
        host.load_state = lambda: None
        self.blocked(host, "state_unreadable")
        host = FakeHost()
        host.save_evidence = lambda *a: False
        self.blocked(host, "evidence_not_saved")


class AfterStart(unittest.TestCase):
    def failing(self, change, status, detail, code):
        host = FakeHost()
        change(host)
        got_code, out = go(host)
        self.assertEqual((got_code, out["status"], out["detail"]), (code, status, detail), out)
        self.assertEqual(host.calls.count("start"), 1)
        self.assertEqual(host.state["needs_human"], detail)
        host.state_of.update(active="inactive", result="success")
        again = go(host, incident="lan-sau")[1]
        self.assertEqual(again["detail"], "locked_until_human_acknowledges")
        self.assertEqual(host.calls.count("start"), 1)

    def test_failures_lock_until_a_human_looks(self):
        self.failing(lambda h: setattr(h, "starts_ok", False), "action_failed", "systemctl_start_failed", 3)
        self.failing(lambda h: setattr(h, "http", False), "verification_failed", "app_or_login_health_check_failed", 4)
        self.failing(lambda h: setattr(h, "crash_after", h.clock + 12), "verification_failed",
                     "app_not_stable_after_start", 4)
        self.failing(lambda h: setattr(h, "fresh", False), "verification_failed",
                     "no_new_fresh_mongodb_telemetry_within_90_seconds", 5)

    def test_worst_case_fits_the_240_second_limit(self):
        self.assertLess(rec.START_WAIT + rec.STABLE_SECONDS + rec.VERIFY_WAIT, 180)

    def test_duplicate_and_attempt_limit(self):
        host = FakeHost()
        for number in ("a", "b"):
            host.state_of.update(active="inactive")
            self.assertEqual(go(host, incident=number)[1]["status"], "recovered")
        host.state_of.update(active="inactive")
        self.assertEqual(go(host, incident="a")[1]["detail"], "duplicate_incident")
        self.assertEqual(go(host, incident="c")[1]["detail"], "attempt_limit_reached")
        host.clock += rec.ATTEMPT_WINDOW + 1
        self.assertEqual(go(host, incident="d")[1]["status"], "recovered")


class JournalReading(unittest.TestCase):
    def host(self, tail, marked):
        self.commands = []

        def run(command, timeout=30):
            self.commands.append(command)
            return marked if "--grep" in command else tail

        return rec.LinuxHost(run=run)

    def test_important_old_lines_are_added_to_the_tail(self):
        tail = (0, f"900.0 h python[1]: ghi thuong\n950.0 h systemd[1]: {FAILED}\n")
        marked = (0, f"100.0 h systemd[1]: {FAILED}\n950.0 h systemd[1]: {FAILED}\n")
        lines = self.host(tail, marked).logs()
        self.assertEqual([w for w, _ in lines], [100.0, 900.0, 950.0])  # xếp theo giờ, không trùng
        self.assertIn(f"-{rec.CRASH_WINDOW // 60 + 1}min", self.commands[1])

    def test_no_match_is_fine_but_a_failed_read_is_not(self):
        tail = (0, "900.0 h python[1]: ghi thuong\n")
        self.assertEqual(len(self.host(tail, (1, "")).logs()), 1)
        self.assertIsNone(self.host(tail, (127, "")).logs())
        self.assertIsNone(self.host((1, ""), (0, "")).logs())


class OldEvidence(unittest.TestCase):
    def test_bang_chung_cu_bi_xoa_moi_duoc_giu(self):
        host = rec.LinuxHost(rec.Paths(state_dir=self._tmp_dir()))
        directory = Path(host.paths.state_dir) / "evidence"
        directory.mkdir(parents=True)
        old_path, new_path = directory / ("a" * 24 + ".json"), directory / ("b" * 24 + ".json")
        old_path.write_text("{}"), new_path.write_text("{}")
        cu = host.now() - (rec.EVIDENCE_KEEP_DAYS + 1) * 86400
        os.utime(old_path, (cu, cu))
        removed = host.cleanup_old_evidence(rec.EVIDENCE_KEEP_DAYS)
        self.assertEqual((removed, old_path.exists(), new_path.exists()), (1, False, True))

    def test_khong_dung_file_ngoai_dang_ten_hoac_ngoai_thu_muc(self):
        host = rec.LinuxHost(rec.Paths(state_dir=self._tmp_dir()))
        directory = Path(host.paths.state_dir) / "evidence"
        directory.mkdir(parents=True)
        la = directory / "khong-phai-ma-bang.json"
        la.write_text("{}")
        os.utime(la, (host.now() - 9999 * 86400,) * 2)
        self.assertEqual(host.cleanup_old_evidence(rec.EVIDENCE_KEEP_DAYS), 0)
        self.assertTrue(la.exists())

    @staticmethod
    def _tmp_dir():
        import tempfile
        return tempfile.mkdtemp(prefix="smiot-evidence-test-")


class NewCauses(unittest.TestCase):
    """Ba mục bổ sung ngày 29/11: hết inode, RAM không đủ để bật, hết file đang mở."""

    def test_het_inode_duoc_nhan_dien_va_don_dung(self):
        host = FakeHost("failed", "exit-code",
                        [(60, "OSError: [Errno 28] No space left on device"), (59, FAILED)],
                        used=50, files=[("app_logs", 6)], inode_pct=90)
        code, out = go(host)
        self.assertEqual((code, out["status"], out["cause"]), (0, "recovered", "inode_full_app_logs"), out)
        self.assertEqual(host.removed, ["app_logs-0"])
        self.assertLessEqual(out["inode_after"], rec.DISK_TARGET)

    def test_het_inode_khong_co_file_duoc_phep_xoa_thi_tu_choi(self):
        host = FakeHost("failed", "exit-code",
                        [(60, "OSError: [Errno 28] No space left on device"), (59, FAILED)],
                        used=50, files=(), inode_pct=95)
        code, out = go(host)
        self.assertEqual((code, out["status"], out["detail"]), (2, "refused", "inode_cleanup_insufficient"), out)
        self.assertNotIn("start", host.calls)

    def test_ram_khong_du_thi_khong_bat(self):
        host = FakeHost(mem_available_mb=100)  # ca "bi dung nham" binh thuong, nhung RAM dang thieu
        code, out = go(host)
        self.assertEqual((code, out["status"], out["detail"]), (2, "refused", "insufficient_memory_to_start"), out)
        self.assertNotIn("start", host.calls)

    def test_ram_du_thi_van_bat_binh_thuong(self):
        host = FakeHost(mem_available_mb=rec.MEM_MIN_AVAILABLE_MB + 1)
        code, out = go(host)
        self.assertEqual((code, out["status"]), (0, "recovered"), out)

    def test_het_file_dang_mo_la_dau_hieu_cam(self):
        host = FakeHost("failed", "exit-code",
                        [(60, "OSError: [Errno 24] Too many open files"), (59, FAILED)])
        code, out = go(host)
        self.assertEqual((code, out["status"], out["detail"]),
                         (2, "refused", "forbidden_sign_too_many_open_files"), out)
        self.assertNotIn("start", host.calls)


class Secrets(unittest.TestCase):
    def test_credentials_are_not_kept_in_evidence_or_output(self):
        host = FakeHost("failed", "exit-code", [(60, "x mongodb://admin:matkhau@127.0.0.1 password=abc123"), (59, FAILED)])
        _, out = go(host)
        text = json.dumps([host.evidence, out])
        self.assertNotIn("matkhau", text)
        self.assertNotIn("abc123", text)


if __name__ == "__main__":
    unittest.main()
