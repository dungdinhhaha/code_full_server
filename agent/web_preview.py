"""XEM TRƯỚC trên máy cục bộ: đúng trang sự cố của app, thêm pha "Agent kiểm chứng".

  python -m agent.web_preview      -> http://127.0.0.1:8091

- Giao diện: pages/incident.py và service/incident_blackbox.py CHỤP TỪ MÁY CHỦ (agent/preview_data/),
  vì bản trên máy chủ khác git. Các phần còn lại dùng mã trong repo (đã so, giống máy chủ).
- Dữ liệu trang: bản chụp từ máy chủ (data.json). Không đọc trực tiếp.
- An toàn: không đọc .env; chặn kết nối ra ngoài máy này; không khởi động MQTT hay bộ lập lịch.
- GPT: chỉ bật khi chạy kèm `--gpt-key-file <file>`. Khi đó chỉ mở thêm đường tới api.shopaikey.com, khoá được
  đọc lúc người dùng bấm "Cho GPT đi tìm" và không in hay ghi ra đâu.
"""
from __future__ import annotations

import importlib.util
import os
import socket
import sys
from pathlib import Path

import dotenv

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = HERE / "preview_data"

# 1. Chặn trước khi nạp bất kỳ mã nào của app.
dotenv.load_dotenv = lambda *args, **kwargs: False
os.environ.update({
    "MONGODB_URI": "mongodb://127.0.0.1:9/?serverSelectionTimeoutMS=200", "MONGODB_DATABASE": "preview_none",
    "DD_API_KEY": "", "DD_APP_KEY": "", "DATADOG_APM_ENABLED": "false", "DATADOG_METRICS_ENABLED": "false",
    "MONGODB_LIVE_INGEST_ENABLED": "false", "AI_ENABLED": "false", "GEMINI_API_KEY": "", "TELEGRAM_BOT_TOKEN": "",
    "SMIOT_DEMO_MODE": "true",
})
_LOCAL = ("127.0.0.1", "::1", "localhost")
_connect, _connect_ex = socket.socket.connect, socket.socket.connect_ex


GPT_HOST = "api.shopaikey.com"
GPT_KEY_FILE = sys.argv[sys.argv.index("--gpt-key-file") + 1] if "--gpt-key-file" in sys.argv[:-1] else None
_gpt_addresses: set[str] = set()
_getaddrinfo = socket.getaddrinfo


def _remember_gpt_addresses(host, *args, **kwargs):
    found = _getaddrinfo(host, *args, **kwargs)
    if GPT_KEY_FILE and host == GPT_HOST:
        _gpt_addresses.update(str(item[4][0]) for item in found)
    return found


socket.getaddrinfo = _remember_gpt_addresses


def _check(address) -> None:
    if not isinstance(address, tuple) or str(address[0]) in _LOCAL:
        return
    if len(address) > 1 and address[1] == 443 and str(address[0]) in _gpt_addresses:
        return
    raise OSError("ban xem truoc chan ket noi ra ngoai")


def _guarded_connect(self, address):
    _check(address)
    return _connect(self, address)


def _guarded_connect_ex(self, address):
    _check(address)
    return _connect_ex(self, address)


socket.socket.connect, socket.socket.connect_ex = _guarded_connect, _guarded_connect_ex

from bson import json_util  # noqa: E402
from nicegui import app, ui  # noqa: E402

import service  # noqa: E402


def _from_snapshot(name: str, filename: str, package):
    spec = importlib.util.spec_from_file_location(name, DATA / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    setattr(package, name.rpartition(".")[2], module)
    return module


_from_snapshot("service.incident_blackbox", "incident_blackbox.py", service)
import pages  # noqa: E402

incident = _from_snapshot("pages.incident", "incident.py", pages)

from agent import mongo_store, web_live  # noqa: E402

SNAPSHOT = json_util.loads((DATA / "data.json").read_text(encoding="utf-8"),
                           json_options=json_util.JSONOptions(tz_aware=True))
BY_ID = {item["tl"]["incident_id"]: (case, item) for case, item in SNAPSHOT.items()}


# 2. Thay các nguồn đọc dữ liệu của trang bằng bản chụp.
def _timeline(incident_id: str, **_):
    return BY_ID[incident_id][1]["tl"] if incident_id in BY_ID else {"found": False, "incident_id": incident_id}


def _datadog(inc: dict):
    found = BY_ID.get(str(inc.get("_id") or inc.get("incident_id")))
    return found[1]["dd"] if found else {"available": False, "reason": "preview"}


incident.build_incident_timeline = _timeline
incident.read_incident_snapshot = _datadog
incident.list_incidents = lambda *args, **kwargs: []
incident.latest_by_case = lambda *args, **kwargs: {}
incident.read_monitor_overview = lambda *args, **kwargs: {"available": False, "reason": "preview"}


def _preview_login() -> bool:
    app.storage.user.update({"authenticated": True, "role": "admin", "fullname": "Admin", "avatar": "admin.png"})
    return True


incident._guard = _preview_login

# 3. Trang đã có lời gọi pha agent; ở bản xem trước chỉ đổi database, khoá và thư mục lượt tìm.
# Ghi liên kết bằng chứng vào MongoDB CỤC BỘ (từ chối máy chủ ở xa), tách khỏi database của app.
os.environ.setdefault("AGENT_MONGO_URI", "mongodb://127.0.0.1:27018")
_DB: list = []


def _database():
    if not _DB:
        db = mongo_store.connect(allow_remote=False, db_name="smiot_agent_preview")
        db.command("ping")
        _DB.append(db)
    return _DB[0]


_render_agent = web_live.render_incident_agent


def _preview_agent(inc: dict) -> None:
    _render_agent(inc, database=_database, key_file=GPT_KEY_FILE or "khong-co", runs_dir=HERE / "runs",
                  footnote="Bản xem trước: bấm Duyệt sẽ ghi vào MongoDB trên máy này, không đụng database của web thật.")


web_live.render_incident_agent = _preview_agent

app.add_static_files("/static", ROOT / "static")


@ui.page("/")
def start():
    ui.navigate.to(f"/incident/{SNAPSHOT['ca3']['tl']['incident_id']}")


if __name__ in {"__main__", "__mp_main__"}:
    ui.run(host="127.0.0.1", port=8091, title="SMIOT (xem trước)", reload=False, show=False,
           storage_secret="chi-dung-cho-ban-xem-truoc-cuc-bo")
