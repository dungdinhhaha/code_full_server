"""CLI:
  python -m agent.cli run                      # chay tren fixture ca 3, khong goi mang
  python -m agent.cli replay agent/runs/X.jsonl
  python -m agent.cli run --provider gemini --allow-external
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

from agent import live_source, mongo_store
from agent.context import make_hook
from agent.core import Budget, EventLog, run_agent
from agent.summary import format_summary
from agent.providers import GeminiProvider, OpenAIProvider, ReplayProvider, ReplayToolbox, RuleProvider
from agent.tools import FixtureSource, Toolbox, parse_time
from agent.tui import SteeredProvider

HERE = Path(__file__).resolve().parent


def show(event: dict) -> None:
    kind, p = event["kind"], event["payload"]
    if kind == "model_decision" and p["type"] == "tool":
        print(f"  [{event['seq']:>2}] goi cong cu: {p['name']}")
    elif kind == "prefetch_result":
        print(f"  [{event['seq']:>2}] gom truoc: {p['call']['name']:<24} {p['result']['status']}")
    elif kind == "model_decision" and p["type"] == "final":
        print(f"  [{event['seq']:>2}] model nop bao cao sau {p.get('latency_s')} giay")
    elif kind == "tool_result":
        print(f"  [{event['seq']:>2}]   -> {p['status']:<11} {p['evidence_id']}")
    elif kind in {"claim_rejected", "provider_error"}:
        print(f"  [{event['seq']:>2}] {kind}: {p.get('reasons') or p.get('error')}")


def print_report(report: dict) -> None:
    c = report["conclusions"]
    if report.get("summary"):
        print("\n=== TOM TAT 3 DONG ===")
        print(format_summary(report["summary"]))
    print("\n=== KET LUAN (harness suy ra tu claim da qua kiem chung) ===")
    print(f"  Dich vu           : {c['service']}")
    print(f"  Van hanh nha mang : {c['operations']}")
    print("\nDa kiem chung:")
    for claim in report["accepted_claims"]:
        print(f"  + {claim['text']}  {claim['evidence']}")
    if report["rejected_claims"]:
        print("\nBi chan:")
        for claim in report["rejected_claims"]:
            print(f"  x {claim.get('text')}  ly do: {claim['reasons']}")
    if report.get("warnings"):
        print("\nCANH BAO CUA HARNESS (khong phu thuoc model):")
        for w in report["warnings"]:
            if w["code"] == "run_after_recovered":
                print(f"  ! Lan chay {w['instance_id'][:8]} bat dau {w['seconds']} giay SAU khi ho so phuc hoi; "
                      f"co buoc {w['steps'][0]}; ho so ghi ket qua: {w.get('recorded_status') or 'khong ghi'}.")
            else:
                print("  ! Co lan chay de trong truong dau vao.")
    if report.get("operations_reasons"):
        print("\nVI SAO CHUA DU BANG CHUNG VE VAN HANH:")
        for reason in report["operations_reasons"]:
            print(f"  - {reason}")
    if report.get("log_search"):
        print("\nDA TIM TRONG NHAT KY:")
        for item in report["log_search"]["searched"]:
            print(f"  - {item['source']}: {item['coverage']}, {item['count']} dong"
                  + (f". {item['note']}" if item.get("note") else ""))
        for found in report["log_search"]["findings"]:
            if found["kind"] == "restart_log_after_command":
                print(f"  * dong khoi dong xuat hien {found['seconds_after_step_start']} giay sau khi buoc Send_command "
                      f"bat dau ({found['note']})")
    print("\nBang chung con thieu:")
    for m in report["missing_evidence"]:
        print(f"  - {m['item']} [{m['match_level']}] {m['note']}")
        for found in m["candidates"]:
            if "step" in found:
                print(f"      ung vien: {found['step']} {found['state']} luc {found['at']} (lan chay {found['instance_id'][:8]})")
            else:
                extra = f"ma {found['command_id']}" if found.get("command_id") else \
                    f"log {', '.join(i for i in found.get('log_ids', []) if i)}" if found.get("log_ids") else ""
                print(f"      ung vien: {found.get('source')} luc {found.get('at')} ({extra})")
    if report["blind_spots"]:
        print("\nDiem mu:")
        for b in report["blind_spots"]:
            print(f"  ? {b['tool']}: {b['reason']}")
    print("\nBuoc tiep theo (DE XUAT CUA MODEL, MA KHONG KIEM CHUNG; nguoi doc lai va quyet dinh):")
    for step in report["next_steps"]:
        print(f"  > {step}")
    print(f"\nDung vi: {report['stop_reason']} | model {report['model_calls']} luot, cong cu {report['tool_calls']} luot")


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="agent")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--fixture", default=str(HERE / "fixtures" / "ca3.json"))
    run.add_argument("--provider", choices=["rule", "gemini", "openai"], default="rule")
    run.add_argument("--model", help="ten model (bat buoc voi openai)")
    run.add_argument("--allow-external", action="store_true", help="cho phep gui du lieu ho so ra nha cung cap model")
    run.add_argument("--log", help="duong dan nhat ky; chay lai cung file de tiep tuc")
    run.add_argument("--no-prefetch", action="store_true", help="de model tu goi tung cong cu (cham hon)")
    run.add_argument("--store", choices=["file", "mongo", "live"], default="file",
                     help="mongo: doc ho so va ghi nhat ky qua AGENT_MONGO_URI (mac dinh chi may cuc bo); live: doc truc tiep MongoDB va Datadog, chi doc")
    run.add_argument("--env-file", help="voi --store live: lay dia chi MongoDB va khoa doc Datadog tu file cau hinh")
    run.add_argument("--incident", help="ma ho so (bat buoc voi --store mongo)")
    run.add_argument("--run-id", help="tiep tuc mot luot da co trong MongoDB")
    run.add_argument("--tui", action="store_true", help="lai tung buoc: tiep tuc, them ghi chu, huy")
    replay = sub.add_parser("replay")
    replay.add_argument("recording", help="duong dan file, hoac ma luot chay khi --store mongo")
    replay.add_argument("--fixture", default=str(HERE / "fixtures" / "ca3.json"))
    replay.add_argument("--store", choices=["file", "mongo"], default="file")
    seed = sub.add_parser("seed-dev", help="nap fixture vao database THU tren may cuc bo")
    seed.add_argument("--fixture", default=str(HERE / "fixtures" / "ca3.json"))
    args = parser.parse_args(argv)

    if args.command == "seed-dev":
        return seed_dev(args.fixture)

    source = FixtureSource(getattr(args, "fixture", str(HERE / "fixtures" / "ca3.json")))
    incident_id = source.data["incident"]["_id"]
    toolbox = Toolbox(source, incident_id)

    if args.command == "replay":
        if args.store == "mongo":
            events = mongo_store.MongoEventLog(mongo_store.connect(), args.recording).read()
        else:
            events = EventLog(Path(args.recording)).read()
        if not events:
            print("ban ghi rong hoac khong ton tai")
            return 1
        with tempfile.TemporaryDirectory() as tmp:
            report = run_agent(events[0]["payload"]["incident_id"], ReplayProvider(events),
                               ReplayToolbox(events, toolbox.registry), EventLog(Path(tmp) / "replay.jsonl"),
                               on_event=show, prefetch=any(e["kind"] == "prefetch_result" for e in events))
        original = next((e["payload"] for e in events if e["kind"] == "run_finished"), None)
        same = bool(original) and original["conclusions"] == report["conclusions"] \
            and original["accepted_claims"] == report["accepted_claims"]
        print_report(report)
        print(f"PHAT LAI (khong goi mang). Trung ban goc: {'co' if same else 'khong'}")
        return 0 if same else 2

    if args.store == "live" and args.provider != "rule":
        print("Du lieu truc tiep chua duoc phep gui ra model ben ngoai. Chi dung --provider rule.")
        return 1
    if args.provider in {"gemini", "openai"}:
        if not args.allow_external:
            print("Nha cung cap model se nhan noi dung ho so. Them --allow-external neu dong y.")
            return 1
        if args.provider == "openai" and not args.model:
            print("Voi openai can --model.")
            return 1
        provider = OpenAIProvider(args.model) if args.provider == "openai" else GeminiProvider()
    else:
        provider = RuleProvider()
    db = run_id = None
    if args.store == "live":
        if not args.incident or not args.log:
            print("Voi --store live can --incident va --log.")
            return 1
        if args.env_file:
            os.environ.update(live_source.read_env_file(args.env_file))
        incident_id = args.incident
        source = live_source.LiveSource(
            mongo_store.connect(), incident_id,
            live_source.datadog_getter(os.getenv("DD_API_KEY", ""), os.getenv("DD_APP_KEY", "")))
        toolbox = Toolbox(source, incident_id)
        log = EventLog(Path(args.log))
        origin = "DOC TRUC TIEP MongoDB va Datadog (chi doc)"
    elif args.store == "mongo":
        if not args.incident:
            print("Voi --store mongo can --incident.")
            return 1
        db = mongo_store.connect()
        mongo_store.ensure_indexes(db)
        incident_id = args.incident
        toolbox = Toolbox(mongo_store.MongoSource(db, incident_id), incident_id)
        run_id = args.run_id or f"run-{uuid.uuid4().hex[:12]}"
        try:
            mongo_store.start_run(db, run_id, incident_id, provider.name)
        except mongo_store.RunAlreadyActive as exc:
            active = db["agent_runs"].find_one({"incident_id": incident_id, "status": "running"}) or {}
            print(f"{exc}. Tiep tuc luot do bang: --run-id {active.get('_id')}")
            return 3
        log = mongo_store.MongoEventLog(db, run_id)
        origin = f"MongoDB database '{db.name}' (ban chup workflow, KHONG doc Datadog truc tiep)"
    else:
        log = EventLog(Path(args.log) if args.log else
                       HERE / "runs" / f"{incident_id}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
        origin = "fixture (du lieu da luu, KHONG phai truc tiep)"
    print(f"Ho so: {incident_id}\nNguon: {origin}\nModel: {provider.name}\n")
    budget = Budget(max_seconds=(240 if args.store == "live" else 90) if args.provider == "rule" else 600)
    prefetch = not args.no_prefetch
    started = time.monotonic()
    try:
        kind = (toolbox.source.section("incident") or {}).get("kind")
    except ConnectionError:
        kind = None
    notes: list = []
    hook, meta = make_hook(kind, notes=notes)
    if args.tui:
        provider = SteeredProvider(provider, notes)

        def hook_with_notes(context, inner=hook):
            return inner(context)
        hook = hook_with_notes
    report = run_agent(incident_id, provider, toolbox, log, budget=budget, on_event=show, prefetch=prefetch,
                       context_hook=hook, meta=meta)
    if db is not None:
        mongo_store.finish_run(db, run_id, report)
    print(f"\n[thoi gian ca luot: {time.monotonic() - started:.1f} giay]")
    print_report(report)
    print(f"Nhat ky: {log.path}" + (f"\nMa luot chay: {run_id}" if run_id else ""))
    return 0


def seed_dev(fixture: str) -> int:
    """Cong cu cho nguoi phat trien (khong phai agent): chi ghi vao database thu cuc bo ten agent_dev."""
    db = mongo_store.connect(allow_remote=False)
    if "agent" not in db.name or "dev" not in db.name:
        print(f"Tu choi nap vao database '{db.name}': ten phai co 'agent' va 'dev'.")
        return 1
    data = FixtureSource(fixture).data
    incident = dict(data["incident"])
    for key in ("opened_at", "detected_at", "recovered_at"):
        incident[key] = parse_time(incident.get(key))
    db["operational_incidents"].replace_one({"_id": incident["_id"]}, incident, upsert=True)
    db["agent_workflow_snapshots"].replace_one({"_id": incident["_id"]},
                                               {"_id": incident["_id"], "runs": data["workflow_runs"]}, upsert=True)
    if data.get("logs"):
        db["agent_log_snapshots"].replace_one({"_id": incident["_id"]},
                                              {"_id": incident["_id"], "logs": data["logs"]}, upsert=True)
    mongo_store.ensure_indexes(db)
    print(f"Da nap ho so {incident['_id']} vao database thu '{db.name}'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
