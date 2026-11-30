"""Test MD2-MD8. Phần cần MongoDB hoặc image sandbox sẽ bị bỏ qua nếu không có."""
import json
import os
import tempfile
import unittest
import uuid
from datetime import timedelta
from pathlib import Path

from agent import mongo_store as ms
from agent import remote, sandbox
from agent.context import active_lessons, compact, load_skill, make_hook
from agent.core import EventLog, run_agent
from agent.diff import compare, spans
from agent.multi import CATALOG, run_team
from agent.providers import RuleProvider, ScriptedProvider
from agent.tools import FixtureSource, Toolbox, parse_time
from agent.tui import SteeredProvider

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "ca3.json"
IID = "INC-SMIOT-20261115T160115-FA002A5E"
URI = os.getenv("AGENT_MONGO_TEST_URI")
FINAL = {"type": "final", "report": {"claims": []}}


def box(change=None):
    source = FixtureSource(FIXTURE)
    if change:
        change(source.data)
    return Toolbox(source, IID)


class Temp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)


class ToolsAndContext(Temp):
    def test_at_least_nine_read_only_tools(self):
        self.assertGreaterEqual(len(box().registry), 9)

    def test_new_tools_report_gaps_honestly(self):
        self.assertEqual(box().call("compute_lot_impact", {})["data"]["reason"],
                         "su_co_cap_dich_vu_ho_so_khong_gan_lo")
        self.assertEqual(box().call("find_similar_incidents", {})["status"], "unavailable")
        similar = box(lambda d: d.update(similar_incidents=[
            {"_id": "INC-A", "kind": "service_down"},
            {"_id": "INC-B", "kind": "service_down", "scenario_run_id": "c3-x"},
            {"_id": "INC-C", "kind": "other"}])).call("find_similar_incidents", {})
        self.assertEqual([r["_id"] for r in similar["data"]["incidents"]], ["INC-A"])
        self.assertIn("fault_started_at", box().call("list_required_evidence", {})["data"]["required"])

    def test_only_approved_unexpired_lessons(self):
        base = {"kind": "service_down", "text": "x", "approved_by": "ky su", "expires_at": "2999-01-01T00:00:00Z"}
        rows = [base, {**base, "approved_by": None}, {**base, "expires_at": "2000-01-01T00:00:00Z"},
                {**base, "expires_at": None}, {**base, "kind": "other"}]
        self.assertEqual(len(active_lessons(rows, "service_down")), 1)

    def test_skill_selection_rejects_path_tricks(self):
        self.assertEqual(load_skill("service_down")["name"], "service_down")
        self.assertEqual(load_skill("../../etc/passwd")["name"], "default")

    def test_compaction_keeps_ids_and_verifier_uses_full_evidence(self):
        seen = {}

        def look(context):
            seen["context"] = context
            return FINAL
        hook, meta = make_hook("service_down", max_chars=1500)
        r = run_agent(IID, ScriptedProvider([look]), box(), EventLog(self.dir / "c.jsonl"), prefetch=True,
                      context_hook=hook, meta=meta)
        history = seen["context"]["history"]
        self.assertTrue(any(h["untrusted_result"]["data"] and "da_nen" in h["untrusted_result"]["data"]
                            for h in history))
        self.assertEqual(len({h["untrusted_result"]["evidence_id"] for h in history}), len(history))
        self.assertIn("run_after_recovered", [w["code"] for w in r["warnings"]])
        small = [{"call": {"name": "x"}, "untrusted_result": {"status": "ok", "data": {}}}]
        self.assertEqual(compact(small, 10_000), small)


class Steering(Temp):
    def test_note_reaches_model_and_quit_cancels(self):
        seen = {}

        def look(context):
            seen["notes"] = context.get("operator_notes")
            return FINAL
        answers = iter(["n xem ky lan chay thu hai", ""])
        provider = SteeredProvider(ScriptedProvider([look]), [], ask=lambda _: next(answers), show=lambda *_: None)
        r = run_agent(IID, provider, box(), EventLog(self.dir / "a.jsonl"), prefetch=True)
        self.assertEqual((seen["notes"], r["stop_reason"]), (["xem ky lan chay thu hai"], "completed"))
        quitter = SteeredProvider(ScriptedProvider([FINAL]), [], ask=lambda _: "q", show=lambda *_: None)
        r = run_agent(IID, quitter, box(), EventLog(self.dir / "b.jsonl"), prefetch=True)
        self.assertEqual(r["stop_reason"], "cancelled")
        self.assertTrue(r["missing_evidence"])


class CompareRuns(Temp):
    def test_diff_and_spans(self):
        a, b = EventLog(self.dir / "a.jsonl"), EventLog(self.dir / "b.jsonl")
        run_agent(IID, RuleProvider(), box(), a)
        run_agent(IID, ScriptedProvider([FINAL]), box(), b, prefetch=True)
        result = compare(a.read(), b.read())
        self.assertIn("accepted", result)
        self.assertNotIn("conclusions", {k for k in result if k == "conclusions" and result[k]["a"] == result[k]["b"]})
        self.assertEqual(compare(a.read(), a.read()), {})
        tree = spans(b.read())
        self.assertEqual(tree["spans"][0]["kind"], "workflow")
        self.assertEqual(tree["metrics"]["smiot.agent.policy_denied"], 0)


class Team(Temp):
    def member(self, name):
        def report(context):
            ids = {h["call"]["name"]: h["untrusted_result"]["evidence_id"] for h in context["history"]}
            claims = [{"type": "fact", "text": f"Y cua {name}.", "evidence": list(ids.values())[:1]}]
            return {"type": "final", "report": {"claims": claims}}
        first = {"type": "tool", "name": CATALOG[name][0], "args": {}}
        forbidden = {"type": "tool", "name": "get_command_ledger" if name == "kham_pha_datadog"
                     else "get_workflow_runs", "args": {}}
        return ScriptedProvider([first, forbidden, report])

    def test_members_are_scoped_and_critic_can_only_demote(self):
        def critic(claims, evidence):
            return [{"index": 0, "reason": "thieu doi chieu"}, {"index": 99, "reason": "khong co"},
                    {"type": "service_recovered", "text": "them vao"}]
        r = run_team(IID, self.member, box(), self.dir, critic=critic)
        self.assertEqual([m["denied"] for m in r["members"]], [1, 1])
        self.assertEqual((len(r["accepted_claims"]), len(r["needs_human_claims"])), (1, 1))
        self.assertEqual(r["conclusions"]["operations"], "chua_du_bang_chung")

    def test_broken_critic_does_not_break_run(self):
        def critic(claims, evidence):
            raise RuntimeError("hong")
        r = run_team(IID, self.member, box(), self.dir, critic=critic)
        self.assertEqual(r["needs_human_claims"], [])


class WebhookLogic(unittest.TestCase):
    TOKEN = "t" * 30

    def call(self, body, token=None, limit=30, limiter=None):
        return remote.handle_webhook({"Authorization": f"Bearer {token or self.TOKEN}"}, body, self.TOKEN,
                                     limiter or remote.RateLimit(limit), lambda i, e: "queued")

    def test_auth_size_fields_and_rate(self):
        good = json.dumps({"incident_id": IID, "event_id": "e1"}).encode()
        self.assertEqual(self.call(good), (202, "queued"))
        self.assertEqual(self.call(good, token="sai" * 10)[0], 401)
        self.assertEqual(self.call(b"x" * 5000)[0], 413)
        self.assertEqual(self.call(b"khong phai json")[0], 400)
        self.assertEqual(self.call(json.dumps({"incident_id": "{$ne:1}", "event_id": "e"}).encode())[0], 422)
        limiter = remote.RateLimit(1)
        self.call(good, limiter=limiter)
        self.assertEqual(self.call(good, limiter=limiter)[0], 429)


class SandboxShape(unittest.TestCase):
    def test_command_is_locked_down(self):
        command = " ".join(sandbox.docker_command("n"))
        for flag in ("--pull never", "--network none", "--read-only", "--cap-drop ALL", "no-new-privileges",
                     "--user 65534:65534", "--memory 256m", "--pids-limit 64"):
            self.assertIn(flag, command)
        for banned in (" -v ", "--volume", "--mount", "--privileged", " -e ", "--env"):
            self.assertNotIn(banned, command)

    def test_oversized_input_denied(self):
        self.assertEqual(sandbox.run_code("pass", "x" * 300_000)["status"], "denied")


@unittest.skipUnless(sandbox.image_present(), f"chưa có image {sandbox.IMAGE}")
class SandboxLive(unittest.TestCase):
    def test_runs_and_blocks_escapes(self):
        self.assertEqual(sandbox.run_code("print(sum(data))", [1, 2, 3])["stdout"].strip(), "6")
        net = "import socket\nsocket.create_connection(('1.1.1.1',53),2)"
        self.assertEqual(sandbox.run_code(net, None)["status"], "error")
        self.assertEqual(sandbox.run_code("open('/etc/x','w')", None)["status"], "error")
        leak = sandbox.run_code("import os;print([k for k in os.environ if 'KEY' in k and k!='GPG_KEY'])", None)
        self.assertEqual(leak["stdout"].strip(), "[]")
        self.assertEqual(sandbox.run_code("while True: pass", None, timeout=4)["status"], "timeout")


@unittest.skipUnless(URI, "cần MongoDB cục bộ (AGENT_MONGO_TEST_URI)")
class QueueIntegration(unittest.TestCase):
    def setUp(self):
        from pymongo import MongoClient

        ms.check_uri(URI)
        self.client = MongoClient(URI, serverSelectionTimeoutMS=4000, tz_aware=True)
        name = f"agent_test_{uuid.uuid4().hex[:8]}"
        self.db = self.client[name]
        self.addCleanup(lambda: (self.client.drop_database(name), self.client.close()))
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        incident = data["incident"]
        for key in ("opened_at", "detected_at", "recovered_at"):
            incident[key] = parse_time(incident[key])
        self.recovered = incident["recovered_at"]
        self.db["operational_incidents"].insert_one(incident)
        self.db["operational_incidents"].insert_one({**incident, "_id": "INC-SEEDED-1", "scenario_run_id": "c3-1"})
        self.db["agent_workflow_snapshots"].insert_one({"_id": IID, "runs": data["workflow_runs"]})
        ms.ensure_indexes(self.db)
        remote.ensure_job_indexes(self.db)

    def test_dedupe_merge_and_work(self):
        self.assertEqual(remote.enqueue(self.db, IID, "e1", "t"), "queued")
        self.assertEqual(remote.enqueue(self.db, IID, "e1", "t"), "duplicate_event")
        self.assertEqual([remote.enqueue(self.db, IID, f"x{i}", "t") for i in range(10)], ["merged"] * 10)
        self.assertEqual(remote.work_one(self.db), "done")
        self.assertIsNone(remote.work_one(self.db))
        self.assertEqual(self.db["agent_runs"].find_one({"incident_id": IID})["status"], "done")

    def test_dead_worker_job_is_resumed_with_same_run(self):
        remote.enqueue(self.db, IID, "e1", "t")
        job = remote.claim(self.db, "w-chet")
        ms.start_run(self.db, job["run_id"], IID, "rule")  # worker chết ở đây, khoá còn treo
        self.assertIsNone(remote.claim(self.db, "w2"))
        self.db["agent_jobs"].update_one({"_id": job["_id"]}, {"$set": {"lease_until": self.recovered}})
        self.assertEqual(remote.work_one(self.db, worker="w2"), "done")
        self.assertEqual(self.db["agent_runs"].count_documents({"incident_id": IID}), 1)

    def test_failing_job_stops_after_max_attempts_and_releases_lock(self):
        def broken():
            raise RuntimeError("model hong")
        remote.enqueue(self.db, IID, "e1", "t")
        results = [remote.work_one(self.db, provider_factory=broken) for _ in range(5)]
        self.assertEqual(results[:remote.MAX_ATTEMPTS], ["retry"] * remote.MAX_ATTEMPTS)
        self.assertEqual(self.db["agent_jobs"].find_one({})["status"], "failed")

    def test_scan_skips_seeded_and_already_verified(self):
        later = self.recovered + timedelta(minutes=30)
        self.assertEqual(remote.scan(self.db, at=self.recovered + timedelta(minutes=1)), [])
        self.assertEqual(remote.scan(self.db, at=later), [IID])
        remote.work_one(self.db)
        self.assertEqual(remote.scan(self.db, at=later), [])


if __name__ == "__main__":
    unittest.main()
