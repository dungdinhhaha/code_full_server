"""Small, checked patch for the live incident page after W3 evidence rollout."""
from __future__ import annotations

import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path


def replace_many(path: Path, pairs: list[tuple[str, str]]) -> None:
    text = path.read_text(encoding="utf-8")
    updated = text
    for old, new in pairs:
        if updated.count(old) != 1:
            raise RuntimeError(f"expected one target in {path.name}, found {updated.count(old)}")
        updated = updated.replace(old, new)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    shutil.copy2(path, path.with_name(path.name + f".bak.{stamp}"))
    tmp = path.with_name(path.name + ".new")
    tmp.write_text(updated, encoding="utf-8")
    compile(updated, str(path), "exec")
    os.replace(tmp, path)


def main() -> None:
    root = Path(sys.argv[1])
    page = root / "pages" / "incident.py"
    replace_many(page, [
        ('    took = format_gap(inc.get("opened_at"), inc.get("recovered_at")) if verdict[0] == "ok" else None',
         '    recovery_start = ((inc.get("fault_started_at") or inc.get("opened_at"))\n'
         '                      if inc.get("kind") == "service_down" else inc.get("opened_at"))\n'
         '    took = format_gap(recovery_start, inc.get("recovered_at")) if verdict[0] == "ok" else None'),
        ('"note": "Từ lúc phát hiện đến lúc phục hồi"',
         '"note": "Từ lúc lỗi bắt đầu đến lúc phục hồi"'),
    ])
    case = root / "agent" / "live_case.py"
    replace_many(case, [('"label": "mất dữ liệu"', '"label": "gián đoạn mẫu trong MongoDB"')])
    print("recovery_labels_patched")


if __name__ == "__main__":
    main()
