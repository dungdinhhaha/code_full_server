"""Tìm bằng chứng không mang mã sự cố: model giả, không mở mạng. Cần kho dữ liệu đã che."""
import json
import unittest

from agent import case_hunt, hunt


def replies(*script):
    queue = list(script)

    def send(payload):
        name, args = queue.pop(0)
        args = args() if callable(args) else args
        return {"choices": [{"message": {"tool_calls": [{"id": "c", "type": "function", "function": {
            "name": name, "arguments": json.dumps(args)}}]}}]}

    return send


@unittest.skipUnless(hunt.CORPUS.exists(), "chua co kho du lieu da che")
class AppDown(unittest.TestCase):
    ITEMS = ["fault_started_at", "application_logs", "command_record", "lot_impact"]

    @classmethod
    def setUpClass(cls):
        cls.case = case_hunt.load_case("ca3")

    def last_row_before_silence(self):
        search = case_hunt.CaseSearch(self.case)
        gap = search.silences("service_logs")["gaps"][0]
        return search, gap

    def test_logs_without_incident_id_are_found_by_time(self):
        _, gap = self.last_row_before_silence()
        self.assertAlmostEqual(gap["seconds"], 207.1, places=1)
        self.assertNotIn("attr", gap["truoc"])  # dòng này không mang mã sự cố
        out = case_hunt.hunt_case(self.case, self.ITEMS, replies(
            ("silences", {"source": "service_logs"}),
            ("submit", {"note": "", "findings": [
                {"item": "fault_started_at", "ref": gap["truoc"]["ref"], "reason": "dong cuoi truoc khi im lang"}]})),
            "gia")
        row = out["accepted"]["fault_started_at"][0]
        self.assertEqual(row["level"], "co_kha_nang")
        self.assertIn("207,1 giây", row["code_note"])

    def test_wrong_findings_are_rejected(self):
        search, gap = self.last_row_before_silence()
        after, before = gap["sau"]["ref"], gap["truoc"]["ref"]
        search.silences("service_logs")
        findings = [
            {"item": "fault_started_at", "ref": after, "reason": "sau luc mo ho so"},
            {"item": "command_record", "ref": before, "reason": "log khong phai lenh"},
            {"item": "lot_impact", "ref": before, "reason": "khong co lo"},
            {"item": "muc_la", "ref": before, "reason": ""},
            {"item": "application_logs", "ref": "service_logs#999999", "reason": "chua xem"}]
        out = case_hunt.verify(search, self.ITEMS, findings)
        self.assertEqual(sum(len(v) for v in out["accepted"].values()), 0)
        self.assertEqual(len(out["rejected"]), 5)

    def test_reasons_come_from_the_data(self):
        text = " ".join(case_hunt.why_missing(self.case, "application_logs"))
        total = len(self.case["service_logs"]["rows"])
        self.assertIn(f"/{total} dòng log dịch vụ quanh sự cố không mang mã sự cố", text)
        self.assertIn("để trống mã sự cố", " ".join(case_hunt.why_missing(self.case, "command_record")))

    def test_submit_is_withheld_until_the_model_has_searched(self):
        offered = []

        def send(payload):
            offered.append([x["function"]["name"] for x in payload["tools"]])
            name = "silences" if "submit" not in offered[-1] else "submit"
            args = {"source": "service_logs"} if name == "silences" else {"note": "", "findings": []}
            return {"choices": [{"message": {"tool_calls": [{"id": "c", "type": "function", "function": {
                "name": name, "arguments": json.dumps(args)}}]}}]}

        out = case_hunt.hunt_case(self.case, self.ITEMS, send, "gia")
        self.assertEqual(["submit" in o for o in offered], [False] * case_hunt.MIN_CALLS + [True])
        self.assertEqual(len(out["steps"]), case_hunt.MIN_CALLS)

    def test_model_failure_is_not_reported_as_absent(self):
        def send(payload):
            raise RuntimeError("HTTP 503")

        out = case_hunt.hunt_case(self.case, self.ITEMS, send, "gia")
        self.assertIn("HTTP 503", out["error"])


if __name__ == "__main__":
    unittest.main()
