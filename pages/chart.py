"""Operator charts backed by MongoDB telemetry, scoped to the signed-in user."""
from datetime import datetime, timedelta, timezone
import math
from nicegui import app, run, ui
from pages.login import check_login
from pages.home import global_topbar, sidebar, CUSTOM_CSS
from pages.farm_overview_component import _allowed_farms
from service.farm_registry import FARM_LABELS
from service.mongodb_store import collection
from components.ui_kit import page_header, panel, echart_base, state_panel, source_note, fmt_time, VN_OFFSET_MS


def _read_chart(farm):
    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=6)
    rows = list(collection("telemetry").find(
        {"meta.farm_key": farm, "meta.measurement_type": "node", "timestamp": {"$gte": start, "$lte": end}},
        {"timestamp": 1, "meta.node_id": 1, "readings": 1},
    ).sort("timestamp", -1).limit(2400).max_time_ms(5000))
    rows.reverse()
    return rows, end


def _chart_options(rows, key, unit):
    groups = {}
    for row in rows:
        value = (row.get("readings") or {}).get(key)
        stamp = row.get("timestamp")
        try:
            value = float(value)
            if not math.isfinite(value) or not isinstance(stamp, datetime):
                continue
        except (TypeError, ValueError):
            continue
        stamp = stamp.replace(tzinfo=stamp.tzinfo or timezone.utc)
        node = str((row.get("meta") or {}).get("node_id", "?"))
        groups.setdefault(node, []).append([int(stamp.timestamp() * 1000) + VN_OFFSET_MS, value])
    if not groups:
        return None
    opts = echart_base()
    opts.update(xAxis={"type": "time"}, yAxis={"type": "value", "name": unit, "scale": True},
                tooltip={"trigger": "axis"}, legend={"show": True},
                series=[{"name": "Node " + node, "type": "line", "showSymbol": False, "data": points}
                        for node, points in groups.items()])
    return opts


@ui.page('/history')
def history_redirect():
    ui.navigate.to('/chart')


@ui.page('/chart')
def chart_page():
    if not check_login():
        return
    ui.add_head_html(f"<style>{CUSTOM_CSS}</style>")
    sidebar(active="Chart")
    farms = _allowed_farms()
    with ui.element('div').classes('main-content'):
        global_topbar("Số liệu vận hành", emoji="", show_farm_selector=False)
        with ui.element('div').classes('content-area'):
            page_header("Số liệu vận hành", "Số đo 6 giờ gần nhất từ MongoDB. Thiết bị trong dự án là thiết bị mô phỏng.")
            if not farms:
                state_panel("empty", "Chưa được cấp nhà màng", "Liên hệ quản trị viên để cấp quyền xem dữ liệu.")
                return
            current = app.storage.user.get("current_farm")
            current = current if current in farms else farms[0]
            selector = ui.select({key: FARM_LABELS.get(key, key) for key in farms}, value=current, label="Nhà màng").props("outlined dense")
            holder = ui.column().classes("w-full")
            busy = {"value": False}
            generation = {"value": 0}

            async def load():
                generation["value"] += 1
                token = generation["value"]
                farm = selector.value
                if farm not in farms:
                    return
                holder.clear()
                with holder:
                    state_panel("loading", "Đang tải số đo", "Đọc MongoDB.")
                try:
                    rows, read_at = await run.io_bound(_read_chart, farm)
                except Exception as exc:
                    if token != generation["value"]:
                        return
                    holder.clear()
                    with holder:
                        state_panel("error", "Không đọc được số đo", f"Lỗi {type(exc).__name__}. Kiểm tra kết nối MongoDB.", action_label="Thử lại", on_action=load)
                    return
                if token != generation["value"]:
                    return
                holder.clear()
                with holder:
                    source_note(f"Nguồn MongoDB telemetry · {len(rows)} mẫu · đọc lúc {fmt_time(read_at)}. Giờ Việt Nam.")
                    if rows:
                        latest = rows[-1].get("timestamp")
                        latest = latest.replace(tzinfo=latest.tzinfo or timezone.utc)
                        if (read_at - latest).total_seconds() > 300:
                            state_panel("stale", "Dữ liệu đã cũ", "Mẫu gần nhất quá 5 phút. Kiểm tra đường truyền và bộ thu dữ liệu.")
                    for key, title, unit in [("air_temp", "Nhiệt độ không khí", "°C"), ("air_hum", "Độ ẩm không khí", "%"),
                                             ("soil_hum", "Độ ẩm đất", "%"), ("ec", "EC đất", "mS/cm")]:
                        with panel(title).classes("w-full"):
                            options = _chart_options(rows, key, unit)
                            if options:
                                ui.echart(options).classes("w-full").style("height:240px")
                            else:
                                state_panel("empty", "Chưa có số đo", "Chưa có mẫu hợp lệ trong 6 giờ vừa qua; không điền số liệu thay thế.")
            selector.on_value_change(lambda _: load())
            ui.timer(0.1, load, once=True)
            ui.timer(30, load)
