"""MongoDB backed harvest-window story built from crop-cycle and telemetry evidence."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from math import exp
from time import perf_counter
from typing import Any

from service.mongodb_store import collection, database

BASE_TEMP_C = 10.0  # context indicator only; cultivar-specific agronomy is not configured
EXPECTED_SAMPLES_PER_DAY = 24  # seeded history cadence is hourly
MIN_COVERAGE = 0.80
MAX_GAP_SECONDS = 3 * 60 * 60


def vpd_kpa(air_temp_c: float, relative_humidity_pct: float) -> float | None:
    """Return air VPD in kPa using Tetens; reject physically invalid inputs."""
    try:
        temperature = float(air_temp_c)
        humidity = float(relative_humidity_pct)
    except (TypeError, ValueError):
        return None
    if not (-80.0 < temperature <= 80.0 and 0.0 <= humidity <= 100.0):
        return None
    saturation_vapor_pressure = 0.6108 * exp(
        17.27 * temperature / (temperature + 237.3)
    )
    return round(saturation_vapor_pressure * (1.0 - humidity / 100.0), 4)


def harvest_pipeline(farm_key: str, start: datetime, end: datetime,
                    source_mode: str = "demo", node_id: int | list[int] | None = None,
                    source_scope: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Aggregate telemetry into daily coverage; keep demo and live data separate."""
    if source_mode == "demo":
        source_query = {"source.demo_seed_version": "smiot-demo-history-v2"}
    elif source_mode == "operational":
        # Current MQTT/virtual-device stream is eligible but explicitly tagged synthetic.
        source_query = {"source.demo_seed_version": {"$exists": False}}
    else:
        # Strict physical/non-synthetic stream, for future real-device-only analysis.
        source_query = {"source.demo_seed_version": {"$exists": False}, "source.synthetic": {"$ne": True}}
    match = {
            "meta.measurement_type": "node", "meta.farm_key": farm_key,
            "timestamp": {"$gte": start, "$lt": end},
            "readings.air_temp": {"$type": "number"}, "meta.node_id": {"$type": "number"},
            **source_query,
        }
    if node_id is not None:
        match["meta.node_id"] = {"$in": node_id} if isinstance(node_id, list) else node_id
    if source_scope:
        match.update(source_scope)
    return [
        {"$match": match},
        {"$set": {
            "vpd_kpa": {"$cond": [
                {"$and": [
                    {"$isNumber": "$readings.air_temp"},
                    {"$isNumber": "$readings.air_hum"},
                    {"$gt": ["$readings.air_temp", -80]},
                    {"$lte": ["$readings.air_temp", 80]},
                    {"$gte": ["$readings.air_hum", 0]},
                    {"$lte": ["$readings.air_hum", 100]},
                ]},
                {"$multiply": [
                    {"$multiply": [0.6108, {"$exp": {"$divide": [
                        {"$multiply": [17.27, "$readings.air_temp"]},
                        {"$add": ["$readings.air_temp", 237.3]},
                    ]}}]},
                    {"$subtract": [1, {"$divide": ["$readings.air_hum", 100]}]},
                ]},
                None,
            ]},
        }},
        {"$setWindowFields": {
            "partitionBy": {"farm": "$meta.farm_key", "node": "$meta.node_id"},
            "sortBy": {"timestamp": 1},
            "output": {"previous_sample_at": {"$shift": {"output": "$timestamp", "by": -1}}},
        }},
        {"$set": {"sample_gap_seconds": {"$cond": [
            {"$ne": ["$previous_sample_at", None]},
            {"$divide": [{"$subtract": ["$timestamp", "$previous_sample_at"]}, 1000]}, None,
        ]}}},
        {"$group": {
            "_id": {"farm": "$meta.farm_key", "node": "$meta.node_id",
                    "day": {"$dateTrunc": {"date": "$timestamp", "unit": "day", "timezone": "UTC"}}},
            "samples": {"$sum": 1}, "first_sample": {"$min": "$timestamp"},
            "last_sample": {"$max": "$timestamp"}, "max_gap_seconds": {"$max": "$sample_gap_seconds"},
            "mean_air_temp_c": {"$avg": "$readings.air_temp"},
            "mean_air_hum_pct": {"$avg": "$readings.air_hum"},
            "mean_soil_temp_c": {"$avg": "$readings.soil_temp"},
            "mean_soil_hum_pct": {"$avg": "$readings.soil_hum"},
            "mean_vpd_kpa": {"$avg": "$vpd_kpa"},
            "vpd_samples": {"$sum": {"$cond": [{"$isNumber": "$vpd_kpa"}, 1, 0]}},
            "min_air_temp_c": {"$min": "$readings.air_temp"}, "max_air_temp_c": {"$max": "$readings.air_temp"},
            "synthetic_samples": {"$sum": {"$cond": [{"$or": [
                {"$eq": ["$source.synthetic", True]},
                {"$ne": [{"$type": "$source.demo_seed_version"}, "missing"]},
            ]}, 1, 0]}},
        }},
        {"$setWindowFields": {
            "partitionBy": {"farm": "$_id.farm", "node": "$_id.node"},
            "sortBy": {"_id.day": 1},
            "output": {"previous_last_sample": {"$shift": {"output": "$last_sample", "by": -1}}},
        }},
        {"$set": {
            "boundary_gap_seconds": {"$cond": [
                {"$ne": ["$previous_last_sample", None]},
                {"$divide": [{"$subtract": ["$first_sample", "$previous_last_sample"]}, 1000]}, 0,
            ]},
            "coverage_pct": {"$min": [100, {"$multiply": [{"$divide": ["$samples", EXPECTED_SAMPLES_PER_DAY]}, 100]}]},
        }},
        {"$set": {
            "max_observed_gap_seconds": {"$max": ["$max_gap_seconds", "$boundary_gap_seconds"]},
            "day_complete": {"$and": [
                {"$gte": ["$coverage_pct", MIN_COVERAGE * 100]},
                {"$lte": [{"$max": ["$max_gap_seconds", "$boundary_gap_seconds"]}, MAX_GAP_SECONDS]},
            ]},
        }},
        {"$set": {
            "gdd_context": {"$cond": ["$day_complete", {"$max": [0, {"$subtract": ["$mean_air_temp_c", BASE_TEMP_C]}]}, None]},
            "eligible_mean_air_temp_c": {"$cond": ["$day_complete", "$mean_air_temp_c", None]},
        }},
        {"$setWindowFields": {
            "partitionBy": {"farm": "$_id.farm", "node": "$_id.node"},
            "sortBy": {"_id.day": 1},
            "output": {
                "cumulative_gdd_context": {"$sum": "$gdd_context", "window": {"documents": ["unbounded", "current"]}},
                "rolling_7d_mean_temp_c": {"$avg": "$eligible_mean_air_temp_c", "window": {"documents": [-6, "current"]}},
            },
        }},
        {"$project": {"_id": 0, "node_id": "$_id.node", "day": "$_id.day", "samples": 1,
                       "first_sample": 1, "last_sample": 1, "mean_air_temp_c": 1, "min_air_temp_c": 1,
                       "max_air_temp_c": 1, "mean_air_hum_pct": 1, "mean_soil_temp_c": 1,
                       "mean_soil_hum_pct": 1, "coverage_pct": 1, "max_observed_gap_seconds": 1,
                       "day_complete": 1, "gdd_context": 1, "cumulative_gdd_context": 1,
                       "rolling_7d_mean_temp_c": 1, "mean_vpd_kpa": 1,
                       "vpd_samples": 1, "synthetic_samples": 1}},
        {"$sort": {"node_id": 1, "day": 1}},
    ]


def list_harvest_lots(farm_key: str = "greenhouse_a") -> list[dict[str, Any]]:
    return list(collection("crop_cycles").find(
        {"farm_key": farm_key},
        {"_id": 0, "lot_id": 1, "crop_name": 1, "fruit_set_at": 1,
         "cultivar": 1, "synthetic": 1, "prediction_demo_id": 1},
    ).sort("fruit_set_at", -1))


def load_live_harvest_inputs(farm_key: str, fruit_set_at: Any,
                             prediction_demo_id: str | None = None,
                             prediction_node_id: int | None = None,
                             prediction_node_ids: list[int] | None = None,
                             operational_farm_stream: bool = False) -> dict[str, Any]:
    """Load operational MongoDB telemetry, excluding fixed historical seed rows."""
    fruit_day = fruit_set_at.date() if isinstance(fruit_set_at, datetime) else fruit_set_at
    if not isinstance(fruit_day, date):
        return {"days": [], "raw_count": 0, "latest_freshness_minutes": None}
    if isinstance(fruit_set_at, datetime) and fruit_set_at.tzinfo is None:
        fruit_set_at = fruit_set_at.replace(tzinfo=timezone.utc)
    start = datetime.combine(fruit_day, time.min, timezone.utc)
    today = datetime.now(timezone.utc).date()
    end = datetime.combine(today, time.min, timezone.utc)
    query = {
        "meta.measurement_type": "node", "meta.farm_key": farm_key,
        "timestamp": {"$gte": start, "$lt": datetime.now(timezone.utc)},
        "readings.air_temp": {"$type": "number"}, "meta.node_id": {"$type": "number"},
        "source.demo_seed_version": {"$exists": False},
    }
    source_scope = None
    if prediction_demo_id:
        source_scope = {"meta.ai_prediction_demo_id": prediction_demo_id}
        query.update(source_scope)
        if prediction_node_id is not None:
            query["meta.node_id"] = prediction_node_id
    selected_nodes = prediction_node_ids or ([prediction_node_id] if prediction_node_id is not None else None)
    if selected_nodes:
        query["meta.node_id"] = {"$in": selected_nodes} if len(selected_nodes) > 1 else selected_nodes[0]
    telemetry = collection("telemetry")
    raw_count = telemetry.count_documents(query)
    latest = telemetry.find_one(
        query, {"_id": 0, "timestamp": 1}, sort=[("timestamp", -1)]
    )
    latest_at = latest.get("timestamp") if latest else None
    if latest_at and latest_at.tzinfo is None:
        latest_at = latest_at.replace(tzinfo=timezone.utc)
    freshness = (round((datetime.now(timezone.utc) - latest_at.astimezone(timezone.utc)).total_seconds() / 60, 1)
                 if latest_at else None)
    daily = list(telemetry.aggregate(
        harvest_pipeline(farm_key, start, end, source_mode="operational",
                         node_id=selected_nodes or prediction_node_id, source_scope=source_scope), allowDiskUse=True
    )) if start < end else []
    if selected_nodes and len(selected_nodes) > 1:
        grouped: dict[date, list[dict[str, Any]]] = {}
        for row in daily:
            day = row["day"].date() if isinstance(row.get("day"), datetime) else row.get("day")
            if isinstance(day, date):
                grouped.setdefault(day, []).append(row)
        merged = []
        average_fields = ("mean_air_temp_c", "mean_air_hum_pct", "mean_soil_temp_c",
                          "mean_soil_hum_pct", "mean_vpd_kpa")
        for day, rows in sorted(grouped.items()):
            row = {"day": day, "complete": len(rows) == len(selected_nodes)
                   and all(item.get("day_complete") for item in rows),
                   "samples": sum(int(item.get("samples", 0)) for item in rows),
                   "synthetic_samples": sum(int(item.get("synthetic_samples", 0)) for item in rows)}
            for field in average_fields:
                values = [float(item[field]) for item in rows if item.get(field) is not None]
                row[field] = sum(values) / len(values) if values else None
            for field, op in (("min_air_temp_c", min), ("max_air_temp_c", max)):
                values = [float(item[field]) for item in rows if item.get(field) is not None]
                row[field] = op(values) if values else None
            row["synthetic"] = any(item.get("synthetic_samples", 0) for item in rows)
            merged.append(row)
        daily = merged
    complete_count = sum(bool(row.get("complete", row.get("day_complete"))) for row in daily)
    possible_days = max(0, (today - fruit_day).days)
    recent_start = today - timedelta(days=7)
    complete_dates = [
        row["day"].date() if isinstance(row.get("day"), datetime) else row.get("day")
        for row in daily if row.get("complete", row.get("day_complete"))
    ]
    recent_complete = sum(isinstance(day, date) and recent_start <= day < today for day in complete_dates)
    latest_complete_day = max((day for day in complete_dates if isinstance(day, date)), default=None)
    return {
        "days": [{**row, "day": row["day"].date() if isinstance(row.get("day"), datetime) else row.get("day"),
                   "complete": bool(row.get("complete", row.get("day_complete")))} for row in daily],
        "raw_count": raw_count,
        "complete_days": complete_count,
        "possible_days": possible_days,
        "coverage_pct": round(complete_count / possible_days * 100, 1) if possible_days else 0.0,
        "recent_complete_days": recent_complete,
        "recent_coverage_pct": round(recent_complete / 7 * 100, 1),
        "latest_complete_day": latest_complete_day,
        "latest_freshness_minutes": freshness,
    }


def load_harvest_story(farm_key: str = "greenhouse_a", lot_id: str | None = None) -> dict[str, Any]:
    """Load one explicitly seeded crop-cycle and its MongoDB telemetry evidence."""
    cycle_query = {"farm_key": farm_key}
    if lot_id:
        cycle_query["lot_id"] = lot_id
    else:
        cycle_query["demo_scenario"] = "harvest_window_v1"
    cycle = collection("crop_cycles").find_one(cycle_query, {"_id": 0})
    if not cycle:
        return {"farm_key": farm_key, "crop_cycle": None, "days": [], "nodes": [], "raw_count": 0,
                "note": "Chưa có mốc ra hoa/thụ phấn được ghi cho nhà kính này; chưa thể tính cửa sổ thu hoạch."}

    # Use an explicit recorded crop stage, never infer one from the forecast date.
    current_stage = cycle.get("current_stage")
    if not current_stage:
        stage_event = collection("traceability_events").find_one(
            {"farm_key": farm_key, "lot_id": cycle.get("lot_id"),
             "event_type": "crop_stage_recorded"},
            {"_id": 0, "stage_code": 1, "stage": 1},
            sort=[("captured_at", -1)],
        )
        if stage_event:
            current_stage = stage_event.get("stage_code") or stage_event.get("stage")
    envelope = None
    if current_stage:
        from service.stage_envelopes import get_effective_stage_envelope
        envelope = get_effective_stage_envelope(
            crop=str(cycle.get("crop_name", "")), stage=str(current_stage),
            effective_at=datetime.now(timezone.utc),
            cultivar=cycle.get("cultivar"),
        )

    pollinated_at = cycle["fruit_set_at"]
    if pollinated_at.tzinfo is None:
        pollinated_at = pollinated_at.replace(tzinfo=timezone.utc)
    today = datetime.now(timezone.utc).date()
    pollination_day = pollinated_at.astimezone(timezone.utc).date()
    start = datetime.combine(pollination_day, time.min, timezone.utc)
    end = datetime.combine(today, time.min, timezone.utc)  # only closed UTC days for coverage
    telemetry = collection("telemetry")
    prediction_demo_id = cycle.get("prediction_demo_id")
    prediction_node_id = cycle.get("prediction_node_id")
    prediction_node_ids = cycle.get("prediction_node_ids")
    operational_farm_stream = cycle.get("prediction_input_mode") == "operational_farm"
    source_scope = ({"meta.ai_prediction_demo_id": prediction_demo_id} if prediction_demo_id else None)
    selected_nodes = prediction_node_ids or ([prediction_node_id] if prediction_node_id is not None else None)
    node_filter = {"$in": selected_nodes} if selected_nodes and len(selected_nodes) > 1 else (
        selected_nodes[0] if selected_nodes else {"$type": "number"})
    query = {"meta.measurement_type": "node", "meta.farm_key": farm_key,
             "timestamp": {"$gte": start, "$lt": end}, "readings.air_temp": {"$type": "number"},
             "meta.node_id": node_filter}
    if prediction_demo_id:
        query.update(source_scope or {})
        query["source.demo_seed_version"] = {"$exists": False}
    elif not operational_farm_stream:
        query["source.demo_seed_version"] = "smiot-demo-history-v2"
    else:
        query["source.demo_seed_version"] = {"$exists": False}
    count_started = perf_counter()
    raw_count = telemetry.count_documents(query)
    count_ms = (perf_counter() - count_started) * 1000
    aggregate_started = perf_counter()
    daily = list(telemetry.aggregate(
        harvest_pipeline(farm_key, start, end,
                         source_mode="operational" if (prediction_demo_id or operational_farm_stream) else "demo",
                         node_id=selected_nodes or prediction_node_id, source_scope=source_scope),
        allowDiskUse=True))
    aggregate_ms = (perf_counter() - aggregate_started) * 1000

    by_node: dict[int, dict[date, dict[str, Any]]] = {}
    for row in daily:
        by_node.setdefault(int(row["node_id"]), {})[row["day"].date()] = row
    elapsed_days = max(0, (today - pollination_day).days)
    dates = [pollination_day + timedelta(days=offset) for offset in range(elapsed_days)]
    nodes: list[dict[str, Any]] = []
    heat_by_node: list[dict[str, Any]] = []
    chart_days: list[dict[str, Any]] = []
    for node_id, indexed in sorted(by_node.items()):
        complete_count = sum(bool(row.get("day_complete")) for row in indexed.values())
        heat_by_node.append({"node_id": node_id,
                             "gdd": round(sum(float(row.get("gdd_context") or 0) for row in indexed.values()), 1)})
        node_rows = []
        for day in dates:
            row = indexed.get(day)
            item = {"date": day, "day_number": (day - pollination_day).days + 1,
                    "node_id": node_id, "complete": bool(row and row.get("day_complete")),
                    "samples": int(row.get("samples", 0)) if row else 0,
                    "coverage_pct": round(float(row.get("coverage_pct", 0)), 1) if row else 0,
                    "mean_air_temp_c": round(float(row["mean_air_temp_c"]), 2) if row else None,
                    "min_air_temp_c": round(float(row["min_air_temp_c"]), 2) if row and row.get("min_air_temp_c") is not None else None,
                    "max_air_temp_c": round(float(row["max_air_temp_c"]), 2) if row and row.get("max_air_temp_c") is not None else None,
                    "mean_air_hum_pct": round(float(row["mean_air_hum_pct"]), 2) if row and row.get("mean_air_hum_pct") is not None else None,
                    "mean_soil_temp_c": round(float(row["mean_soil_temp_c"]), 2) if row and row.get("mean_soil_temp_c") is not None else None,
                    "mean_soil_hum_pct": round(float(row["mean_soil_hum_pct"]), 2) if row and row.get("mean_soil_hum_pct") is not None else None,
                    "rolling_7d_mean_temp_c": round(float(row["rolling_7d_mean_temp_c"]), 2) if row and row.get("rolling_7d_mean_temp_c") is not None else None,
                    "mean_vpd_kpa": round(float(row["mean_vpd_kpa"]), 3) if row and row.get("mean_vpd_kpa") is not None else None,
                    "vpd_samples": int(row.get("vpd_samples", 0)) if row else 0,
                    "gdd_context": round(float(row["gdd_context"]), 2) if row and row.get("gdd_context") is not None else None,
                    "cumulative_gdd_context": round(float(row["cumulative_gdd_context"]), 2) if row and row.get("cumulative_gdd_context") is not None else None}
            item["synthetic_samples"] = int(row.get("synthetic_samples", 0)) if row else 0
            node_rows.append(item)
            if row:
                chart_days.append(item)
        nodes.append({"node_id": node_id, "complete_days": complete_count, "expected_days": elapsed_days,
                      "missing_days": [row["date"].isoformat() for row in node_rows if not row["complete"]],
                      "coverage_pct": round((complete_count / elapsed_days) * 100, 1) if elapsed_days else 0,
                      "daily": node_rows})

    early = pollination_day + timedelta(days=int(cycle["harvest_days_min"]))
    late = pollination_day + timedelta(days=int(cycle["harvest_days_max"]))
    days_to_early = (early - today).days
    days_to_late = (late - today).days
    latest_query = {"meta.measurement_type": "node", "meta.farm_key": farm_key,
                    "readings.air_temp": {"$type": "number"}, "meta.node_id": {"$type": "number"},
                    "source.demo_seed_version": {"$exists": False}}
    if selected_nodes:
        latest_query["meta.node_id"] = {"$in": selected_nodes}
    latest_rows = list(telemetry.find(
        latest_query, {"_id": 0, "timestamp": 1, "meta.node_id": 1,
                       "readings.air_temp": 1, "readings.air_hum": 1,
                       "readings.soil_temp": 1, "readings.soil_hum": 1}
    ).sort("timestamp", -1).limit(100))
    latest_by_node = {}
    for item in latest_rows:
        latest_by_node.setdefault(item.get("meta", {}).get("node_id"), item)
    latest_node_samples = list(latest_by_node.values())
    latest = latest_node_samples[0] if latest_node_samples else None
    latest_at = latest["timestamp"] if latest else None
    if latest_at and latest_at.tzinfo is None:
        latest_at = latest_at.replace(tzinfo=timezone.utc)
    freshness_minutes = round((datetime.now(timezone.utc) - latest_at.astimezone(timezone.utc)).total_seconds() / 60, 1) if latest_at else None

    return {
        "farm_key": farm_key, "crop_cycle": cycle, "pollination_day": pollination_day,
        "current_stage": current_stage,
        "stage_envelope": envelope,
        "harvest_early": early, "harvest_late": late, "days_since_pollination": elapsed_days,
        "reference_day": pollination_day + timedelta(days=int(cycle.get("reference_day", 39))),
        "days_to_early": days_to_early, "days_to_late": days_to_late,
        "raw_count": raw_count, "daily_count": len(daily), "raw_count_ms": round(count_ms, 2),
        "aggregation_ms": round(aggregate_ms, 2), "nodes": nodes, "chart_days": chart_days,
        "heat_by_node": heat_by_node,
        "latest_freshness_minutes": freshness_minutes,
        "latest_node_samples": latest_node_samples,
        "complete_node_days": sum(node["complete_days"] for node in nodes),
        "possible_node_days": sum(node["expected_days"] for node in nodes),
        "coverage_pct": round(sum(node["complete_days"] for node in nodes) / max(1, sum(node["expected_days"] for node in nodes)) * 100, 1),
        "pipeline": [
            {"stage": "$match", "purpose": "Chọn đúng nhà kính, node, mốc thụ phấn và dữ liệu nhiệt độ."},
            {"stage": "$setWindowFields + $group", "purpose": "Tính khoảng cách bản tin rồi gom mẫu theo ngày trong MongoDB."},
            {"stage": "$set", "purpose": "Chấm độ phủ ngày; chỉ ngày đủ mẫu và không có khoảng trống dài mới tính nhiệt tích lũy."},
            {"stage": "$setWindowFields", "purpose": "Tạo GDD ngữ cảnh lũy kế và nhiệt độ trung bình trượt 7 ngày theo node."},
        ],
        "derived_metrics": {"vpd": "Tính trong MongoDB từ nhiệt độ và độ ẩm không khí theo Tetens; chỉ hiện khi cả hai số đo hợp lệ.",
                            "dli": None, "dli_status": "unavailable_no_persisted_par_or_radiation_series"},
        "metric_units": {"mean_air_temp_c": "°C", "rolling_7d_mean_temp_c": "°C",
                         "mean_vpd_kpa": "kPa", "gdd_context": "°C·day",
                         "cumulative_gdd_context": "°C·day", "coverage_pct": "%",
                         "max_observed_gap_seconds": "s"},
        "note": "Các ngày 33, 36, 39, 42, 45 là mốc lấy mẫu của nghiên cứu giống dưa lưới Khang Nguyên (Galia), không phải khoảng thu hoạch áp dụng cho mọi giống. Giống của lô diễn tập chưa được xác nhận; lịch này chỉ nhắc kiểm tra quả, không dự báo ngày hái đã hiệu chuẩn. Tích nhiệt chỉ dùng chuỗi lịch sử gieo theo giờ v2; độ tươi bản tin được xem riêng từ luồng mô phỏng live, không trộn hai nhịp lấy mẫu. DLI chưa được tính vì MongoDB chưa lưu chuỗi PAR/bức xạ có tần suất phù hợp.",
    }
