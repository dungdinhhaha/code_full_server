"""Refresh a service incident when the background agent finishes."""
from __future__ import annotations

import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path


def main() -> None:
    path = Path(sys.argv[1]) / "pages" / "incident.py"
    old = '''                sig = (inc.get("status"), len(tl.get("events") or []), str(inc.get("recovered_at")),
                       dd.get("monitor_state"), dd.get("latest_at"), dd.get("reason"),'''
    new = '''                agent_completed = None
                if inc.get("kind") == "service_down":
                    def latest_agent_completion():
                        from service.mongodb_store import collection
                        row = collection("agent_recovery_reports").find_one(
                            {"incident_id": incident_id}, {"completed_at": 1},
                            sort=[("created_at", -1)])
                        return str(row.get("completed_at")) if row else None
                    try:
                        agent_completed = await run.io_bound(latest_agent_completion)
                    except Exception:
                        agent_completed = None
                sig = (inc.get("status"), len(tl.get("events") or []), str(inc.get("recovered_at")),
                       str((inc.get("recovery_verification") or {}).get("verified_at")), agent_completed,
                       dd.get("monitor_state"), dd.get("latest_at"), dd.get("reason"),'''
    text = path.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise RuntimeError(f"expected one target, found {text.count(old)}")
    updated = text.replace(old, new)
    compile(updated, str(path), "exec")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    shutil.copy2(path, path.with_name(path.name + f".bak.{stamp}"))
    temp = path.with_name(path.name + ".new")
    temp.write_text(updated, encoding="utf-8")
    os.replace(temp, path)
    print("agent_autorefresh_patched")


if __name__ == "__main__":
    main()
