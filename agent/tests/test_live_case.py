"""Dựng dữ liệu cho hồ sơ bất kỳ: MongoDB và Datadog giả, không mở mạng."""
import json
import unittest
from datetime import datetime, timezone

from agent import case_hunt, live_case


class Cursor(list):
    def sort(self, *args):
        return self

    def limit(self, n):
        return Cursor(self[:n])


class Collection:
    def __init__(self, rows, fail=False):
        self.rows, self.fail = rows, fail

    def find_one(self, query=None, *args, **kwargs):
        return next((dict(r) for r in self.rows if r.get("_id") == query.get("_id")), None)

    def find(self, *args, **kwargs):
        if self.fail:
            raise OSError("mat ket noi")
        return Cursor(dict(r) for r in self.rows)


class DB(dict):
    name = "gia"

    def __getitem__(self, name):
        return self.get(name, Collection([]))


def incident(kind, **extra):
    return {"_id": "INC-X", "kind": kind, "status": "observed", "farm_key": "_system",
            "opened_at": datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc), "evidence": {}, **extra}


def datadog(path, params=None):
    if path.startswith("/api/v2/workflows/"):
        return {"data": []}
    return {"data": [{"attributes": {"timestamp": "2026-11-28T10:59:00Z", "message": "mail a@vi-du.com ip 10.1.1.1",
                                     "attributes": {"command_id": "c1", "user": {"email": "b@vi-du.com"}}}}]}


class LiveCase(unittest.TestCase):
    def build(self, row, get=datadog, **collections):
        db = DB(operational_incidents=Collection([row]), **collections)
        return live_case.build(db, "INC-X", get, now=datetime(2026, 11, 28, 15, 0, tzinfo=timezone.utc))

    def test_any_kind_can_be_built_and_searched(self):
        case, report = self.build(incident("detector_heartbeat_missing"))
        items = [m["item"] for m in report["missing_evidence"]]
        self.assertIn("fault_started_at", items)
        self.assertNotIn("command_record", items)  # ca không gửi lệnh
        self.assertNotIn("lot_impact", items)      # sự cố cấp hệ thống
        self.assertIn("service_logs", case_hunt.CaseSearch(case).sets)
        self.assertEqual(case["original"]["recovered_at"], "2026-11-28T12:00:00Z")  # hồ sơ mở: chỉ xét một giờ
        self.assertIsNone(case["original"]["recorded_recovery"])

    def test_sensitive_values_are_removed(self):
        case, _ = self.build(incident("false_offline"))
        text = json.dumps(case, ensure_ascii=False, default=str)
        for value in ("a@vi-du.com", "b@vi-du.com", "10.1.1.1"):
            self.assertNotIn(value, text)

    def test_unreadable_source_is_reported_not_empty(self):
        def down(path, params=None):
            raise ConnectionError("403")

        case, report = self.build(incident("false_offline"), get=down,
                                  action_ledger=Collection([], fail=True))
        self.assertTrue({"logs", "action_ledger"} <= set(case["unavailable"]))
        levels = {m["item"]: m["match_level"] for m in report["missing_evidence"]}
        self.assertEqual(levels["application_logs"], "unavailable")

    def test_missing_incident(self):
        with self.assertRaises(KeyError):
            live_case.build(DB(), "khong-co", datadog)

    def test_log_of_another_node_or_farm_is_rejected(self):
        lines = ['[WARNING] {"event":"x","farm":"nha_a","node":1,', '[WARNING] {"event":"x","farm":"nha_b","node":2,',
                 '[WARNING] {"event":"x","farm":"nha_a","node":2,', "[INFO] dong khong ghi nha mang"]

        def logs(path, params=None):
            if path.startswith("/api/v2/workflows/"):
                return {"data": []}
            if "@incident.id" in params["filter[query]"]:
                return {"data": []}
            return {"data": [{"attributes": {"timestamp": f"2026-11-28T10:59:0{i}Z", "message": text}}
                             for i, text in enumerate(lines)]}

        case, _ = self.build(incident("false_offline", farm_key="nha_a", node_id=2), get=logs)
        search = case_hunt.CaseSearch(case)
        search.call("search", {"source": "service_logs", "text": ""})
        out = case_hunt.verify(search, ["application_logs"], [
            {"item": "application_logs", "ref": f"service_logs#{i}", "reason": ""} for i in range(4)])
        self.assertEqual([r["ref"] for r in out["accepted"]["application_logs"]], ["service_logs#2", "service_logs#3"])
        self.assertEqual([r["why"] for r in out["rejected"]], ["bản ghi của nút khác", "bản ghi của nhà màng khác"])

    def test_nothing_is_written(self):
        class Strict(Collection):
            def __getattr__(self, name):
                raise AssertionError("goi ham ghi: " + name)

        self.build(incident("plc_safety_trip"), action_ledger=Strict([]), notifications=Strict([]))


if __name__ == "__main__":
    unittest.main()
