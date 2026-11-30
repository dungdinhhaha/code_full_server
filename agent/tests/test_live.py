"""Nguồn đọc trực tiếp, kiểm bằng MongoDB và Datadog giả (không mở mạng)."""
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from agent import live_source as ls
from agent.cli import main
from agent.core import EventLog, run_agent
from agent.providers import RuleProvider
from agent.tools import Toolbox

FIXTURE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "ca3.json").read_text(encoding="utf-8"))
IID = FIXTURE["incident"]["_id"]


class Cursor(list):
    def sort(self, *args):
        return self

    def limit(self, *args):
        return self


class Collection:
    def __init__(self, rows):
        self.rows = rows

    def find_one(self, query=None, *args, **kwargs):
        return next((dict(r) for r in self.rows if r.get("_id") == (query or {}).get("_id")), None)

    def find(self, *args, **kwargs):
        return Cursor()

    def insert_one(self, *args):
        raise AssertionError("khong duoc ghi")


class FakeDB:
    name = "gia"

    def __getitem__(self, name):
        return Collection([FIXTURE["incident"]] if name == "operational_incidents" else [])


def api_run(run):
    """Dựng phản hồi giống dạng REST của Datadog, kèm thông tin người dùng để kiểm việc loại bỏ."""
    return {"data": {"attributes": {
        "instanceStatus": {"displayName": run["status"]}, "startTimestamp": run["start"],
        "endTimestamp": run["end"], "trigger": run["trigger"], "stepStateAssociations": run["steps"],
        "sourceForTemplating": {"initiator": {"email": "nguoi@example.com"}}}}}


def log_item(identifier, ts, message=""):
    return {"id": identifier, "attributes": {"timestamp": ts, "message": message}}


class FakeDatadog:
    def __init__(self, logs_down=False, empty=False):
        self.calls, self.logs_down, self.empty = [], logs_down, empty

    def __call__(self, path, params=None):
        self.calls.append((path, dict(params or {})))
        if path.startswith("/api/v2/workflows/"):
            return api_run(next(r for r in FIXTURE["workflow_runs"] if path.endswith(r["instance_id"])))
        if self.logs_down:
            raise ConnectionError("Datadog trả HTTP 403")
        if self.empty:
            return {"data": []}
        if "@incident.id" in params["filter[query]"]:
            return {"data": [log_item("A", "2026-11-15T16:04:12.595Z"), log_item("B", "2026-11-15T16:06:05.825Z")]}
        if "page[cursor]" not in params:
            return {"data": [log_item("S1", "2026-11-15T16:00:36.283Z", "token=abc123 gui toi 10.1.2.3")],
                    "meta": {"page": {"after": "tiep"}}}
        return {"data": [log_item("S2", "2026-11-15T16:04:03.421Z",
                                  "[INFO] [OBSERVABILITY] Datadog LLM Observability enabled")]}


def run_live(datadog):
    source = ls.LiveSource(FakeDB(), IID, datadog)
    with tempfile.TemporaryDirectory() as tmp:
        log = EventLog(Path(tmp) / "run.jsonl")
        report = run_agent(IID, RuleProvider(), Toolbox(source, IID), log, prefetch=True)
        return source, report, json.dumps(log.read(), ensure_ascii=False)


class Live(unittest.TestCase):
    def test_same_findings_as_saved_export(self):
        _, report, _ = run_live(FakeDatadog())
        levels = {m["item"]: m["match_level"] for m in report["missing_evidence"]}
        self.assertEqual(levels, {"fault_started_at": "probable", "application_logs": "probable",
                                  "lot_impact": "not_searched", "command_record": "exact"})
        self.assertEqual(report["conclusions"], {"service": "da_phuc_hoi", "operations": "chua_du_bang_chung"})
        silence = next(f for f in report["log_search"]["findings"] if f["kind"] == "fault_start_window")
        self.assertEqual(silence["silence_s"], 207.1)

    def test_user_data_and_secrets_never_reach_the_log(self):
        _, _, text = run_live(FakeDatadog())
        for value in ("nguoi@example.com", "abc123", "10.1.2.3"):
            self.assertNotIn(value, text)

    def test_each_source_is_read_once(self):
        datadog = FakeDatadog()
        run_live(datadog)
        paths = [(p, q.get("filter[query]"), q.get("page[cursor]")) for p, q in datadog.calls]
        self.assertEqual(len(paths), len(set(paths)))

    def test_unreadable_logs_are_not_reported_as_absent(self):
        _, report, _ = run_live(FakeDatadog(logs_down=True))
        levels = {m["item"]: m["match_level"] for m in report["missing_evidence"]}
        self.assertEqual(levels["fault_started_at"], "unavailable")
        self.assertEqual(levels["application_logs"], "unavailable")

    def test_zero_rows_is_not_not_found(self):
        source, report, _ = run_live(FakeDatadog(empty=True))
        self.assertEqual({s["coverage"] for s in source.section("logs")["searches"]}, {"partial"})
        self.assertNotIn("not_found", {m["match_level"] for m in report["missing_evidence"]
                                       if m["item"] in ("fault_started_at", "application_logs")})

    def test_truncated_window_gives_no_silence(self):
        def endless(path, params=None):
            if path.startswith("/api/v2/workflows/"):
                return FakeDatadog()(path, params)
            return {"data": [log_item("x", "2026-11-15T16:00:00Z"), log_item("y", "2026-11-15T16:03:00Z")],
                    "meta": {"page": {"after": "con"}}}
        logs = ls.LiveSource(FakeDB(), IID, endless).section("logs")
        self.assertEqual({s["coverage"] for s in logs["searches"]}, {"partial"})
        self.assertEqual(logs["silences"], [])

    def test_database_wrapper_exposes_reads_only(self):
        collection = ls.ReadOnlyDB(FakeDB())["operational_incidents"]
        for name in ("insert_one", "update_one", "delete_one", "aggregate", "create_index", "drop"):
            self.assertFalse(hasattr(collection, name), name)

    def test_missing_keys_and_bad_ids(self):
        with self.assertRaises(ConnectionError):
            ls.datadog_getter("", "")("/api/v1/monitor")
        with self.assertRaises(ConnectionError):
            ls.parse_run("a", "b", {"errors": ["x"]})

    def test_env_file_gives_only_four_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "app.env"
            path.write_text("MONGODB_URI=\"mongodb://127.0.0.1\"\nDD_API_KEY=k\nOTHER_TOKEN=z\n", encoding="utf-8")
            self.assertEqual(ls.read_env_file(str(path)),
                             {"AGENT_MONGO_URI": "mongodb://127.0.0.1", "DD_API_KEY": "k"})

    def test_live_data_never_goes_to_external_model(self):
        out = StringIO()
        with redirect_stdout(out):
            code = main(["run", "--store", "live", "--incident", IID, "--log", "khong-dung.jsonl",
                         "--provider", "openai", "--model", "m", "--allow-external"])
        self.assertEqual(code, 1)
        self.assertFalse(Path("khong-dung.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
