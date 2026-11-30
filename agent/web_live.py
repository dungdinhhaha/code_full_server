"""Nối pha "Agent điều tra" vào trang sự cố. Web thật và bản xem trước cùng đi qua `render_incident_agent`.

- Hai sự cố trong CASES dùng dữ liệu đã chụp; hồ sơ khác đọc trực tiếp MongoDB và nhật ký SMIOT (live_case).
- Nút gọi AI chỉ hiện khi file khoá đọc được; khoá chỉ đọc lúc bấm, không in và không ghi ra đâu.
- Duyệt bằng chứng chỉ ghi vào `incident_evidence_links`.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from nicegui import app, run, ui

from agent import case_hunt, hunt, live_case, live_source, recover_agent
from agent.context import make_hook
from agent.core import EventLog, redact, run_agent
from agent.providers import RuleProvider
from agent.tools import FixtureSource, Toolbox
from agent.web_case import CASE_CSS, MODEL, render_case_phase
from agent.web_panel import PANEL_CSS
from components.ui_kit import state_panel

HERE = Path(__file__).resolve().parent
AGENT_CSS = PANEL_CSS + CASE_CSS
CASES = {"INC-SMIOT-20261115T160115-FA002A5E": "ca3", "INC-SMIOT-20261115T030540-1D615E1F": "ca2"}
AI_URL = "https://api.shopaikey.com/v1/chat/completions"
KEY_FILE = os.getenv("SMIOT_AI_KEY_FILE", "/etc/smiot/ai.key")
RUNS_DIR = os.getenv("SMIOT_AI_RUNS_DIR", "/var/lib/smiot-agent/runs")
FOOTNOTE = ("AI agent tìm trên dữ liệu của sự cố đã chụp và che ngày 28/11. "
            "Duyệt chỉ thêm liên kết bằng chứng, không sửa hồ sơ.")
LIVE_FOOTNOTE = ("AI agent đọc MongoDB và nhật ký SMIOT của sự cố này, đã che thông tin nhạy cảm. "
                 "Duyệt chỉ thêm liên kết bằng chứng, không sửa hồ sơ.")
LIVE_TTL = 600
log = logging.getLogger("smiot.agent")
_live: dict[str, tuple[float, dict, dict]] = {}

_saved: dict[str, dict] = {}
_reports: dict[str, dict] = {}
_running: set[str] = set()
_lock = threading.Lock()


def _report(case: str) -> dict:
    """Danh sách mục còn thiếu, lập bằng luật trên dữ liệu đã lưu (không gọi model)."""
    if case not in _reports:
        source = FixtureSource(str(HERE / "fixtures" / f"{case}.json"))
        incident_id = source.data["incident"]["_id"]
        hook, meta = make_hook((source.section("incident") or {}).get("kind"))
        with tempfile.TemporaryDirectory() as tmp:
            _reports[case] = run_agent(incident_id, RuleProvider(), Toolbox(source, incident_id),
                                       EventLog(Path(tmp) / "run.jsonl"), prefetch=True,
                                       context_hook=hook, meta=meta)
    return _reports[case]


def last_run(runs_dir: str | Path, incident_id: str) -> dict | None:
    """Lượt tìm gần nhất đã chạy xong, để không phải gọi lại khi mở trang."""
    try:
        paths = sorted(Path(runs_dir).glob(f"tim-{incident_id}-*.json"), reverse=True)
    except OSError:
        return None
    for path in paths:
        try:
            out = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not out.get("error") and out.get("steps"):
            day, clock = path.stem.split("-")[-2:]
            out.setdefault("ran_at", f"{clock[:2]}:{clock[2:4]} {day[6:8]}/{day[4:6]}")
            out.setdefault("unopened", {})
            return out
    return None


def read_key(key_file: str | Path) -> str | None:
    """Nhận dòng `API-KEY: ...` hoặc một dòng chỉ có khoá."""
    try:
        lines = [x.strip() for x in Path(key_file).read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    except (OSError, UnicodeError):
        return None
    for line in lines:
        name, separator, value = line.partition(":")
        if separator and name.strip().upper() == "API-KEY":
            return value.strip() or None
    if len(lines) == 1 and " " not in lines[0] and len(lines[0]) >= 20:
        return lines[0]
    return None


def searcher(key_file: str | Path | None, runs_dir: str | Path) -> Callable | None:
    """Hàm cho AI agent đi tìm, hoặc None nếu chưa có khoá."""
    if not key_file or read_key(key_file) is None:
        return None

    def search(case: dict, items: list[str]) -> dict:
        incident_id = case["original"]["_id"]
        with _lock:
            if incident_id in _running:
                raise RuntimeError("dang co mot luot tim khac cho su co nay")
            _running.add(incident_id)
        try:
            send = hunt.chat_sender(AI_URL, read_key(key_file) or "", attempts=6)
            steps: list = []
            out = case_hunt.hunt_case(case, items, send, MODEL, steps)
            out["ran_at"] = time.strftime("%H:%M %d/%m")
            try:
                path = Path(runs_dir) / f"tim-{incident_id}-{time.strftime('%Y%m%d-%H%M%S')}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(redact({**out, "log": steps}), ensure_ascii=False, indent=1),
                                encoding="utf-8")
            except OSError as exc:  # không lưu được thì vẫn trả kết quả cho người xem
                log.warning("khong luu duoc luot tim: %s", type(exc).__name__)
            return out
        finally:
            with _lock:
                _running.discard(incident_id)

    return search


def cause_diagnoser(key_file: str | Path | None, snapshot: dict | None = None) -> Callable | None:
    """Hàm cho khối 'Chẩn đoán nguyên nhân' (thử nghiệm), hoặc None nếu chưa có khoá.

    Live incidents use the saved pre-recovery snapshot; fixture cases use the demo snapshot."""
    if not key_file or read_key(key_file) is None:
        return None

    def diagnose() -> dict:
        send = hunt.chat_sender(AI_URL, read_key(key_file) or "", attempts=6)
        if snapshot:
            from agent.live_recovery import SnapshotHost
            return recover_agent.diagnose(SnapshotHost(snapshot), send, MODEL)
        return recover_agent.diagnose(recover_agent.demo_ca3_host(), send, MODEL)

    return diagnose


def app_database():
    from service.mongodb_store import database

    return database()


def build_live(incident_id: str, database: Callable) -> tuple[dict, dict]:
    """Đọc dữ liệu của hồ sơ (chỉ đọc), nhớ tạm để trang tự làm mới không đọc lại liên tục."""
    cached = _live.get(incident_id)
    if cached and time.time() - cached[0] < LIVE_TTL:
        return cached[1], cached[2]
    get = live_source.datadog_getter(os.getenv("DD_API_KEY", ""), os.getenv("DD_APP_KEY", ""), timeout=15)
    case, report = live_case.build(database(), incident_id, get)
    if len(_live) > 60:
        _live.clear()
    _live[incident_id] = (time.time(), case, report)
    return case, report


def _render_live(incident_id: str, database: Callable, key_file, runs_dir, user: str,
                 extra: Callable | None = None) -> None:
    box = ui.element("div").style("width:100%")
    with box:
        state_panel("loading", "Agent đang đọc hồ sơ", "Đọc MongoDB và nhật ký SMIOT, chỉ đọc.")

    async def load() -> None:
        try:
            case, report = await run.io_bound(build_live, incident_id, database)
        except Exception as exc:
            log.exception("khong doc duoc du lieu cho pha agent")
            box.clear()
            with box:
                state_panel("error", "Agent không đọc được hồ sơ này", f"Lỗi {type(exc).__name__}.")
                if extra is not None:
                    extra()
            return
        box.clear()
        with box:
            recovery_report = None
            if case["original"].get("kind") == "service_down":
                try:
                    recovery_report = database()["agent_recovery_reports"].find_one(
                        {"incident_id": incident_id}, sort=[("created_at", -1)])
                except Exception as exc:
                    log.warning("khong doc duoc bao cao phuc hoi: %s", type(exc).__name__)
            render_case_phase(incident_id, report, incident_id, searcher(key_file, runs_dir), _saved, database,
                              user, footnote=LIVE_FOOTNOTE, case=case,
                              diagnose_cause=cause_diagnoser(key_file, recovery_report.get("snapshot"))
                              if recovery_report else None,
                              recovery_report=recovery_report, extra=extra)

    with box:
        ui.timer(0.1, load, once=True)


def render_incident_agent(inc: dict, database: Callable | None = None, key_file: str | Path | None = None,
                          runs_dir: str | Path | None = None, footnote: str = FOOTNOTE,
                          user: str | None = None, extra: Callable | None = None) -> None:
    incident_id = str(inc.get("_id") or inc.get("incident_id") or "")
    if not incident_id:
        return
    case = None  # All web investigations now read current incident evidence.  # ca đã chụp sẵn dữ liệu; hồ sơ khác thì đọc trực tiếp
    key = case or incident_id
    runs_dir = runs_dir or RUNS_DIR
    if key not in _saved and (found := last_run(runs_dir, incident_id)):
        _saved[key] = found
    if user is None:
        user = app.storage.user.get("fullname") or app.storage.user.get("username") or ""
    if case is None:
        _render_live(incident_id, database or app_database, key_file or KEY_FILE, runs_dir, user, extra)
        return
    with ui.element("div").style("width:100%"):
        render_case_phase(case, _report(case), incident_id, searcher(key_file or KEY_FILE, runs_dir), _saved,
                          database or app_database, user, footnote=footnote,
                          diagnose_cause=cause_diagnoser(key_file or KEY_FILE) if case == "ca3" else None)
