"""Mongo-backed melon harvest prediction using the reference Ridge model.

The model input is rebuilt from the selected crop-cycle's daily MongoDB telemetry.
The shipped model was trained on the reference repository's generated dataset, so
the result is explicitly marked as a demo model until real harvest labels exist.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any


MODEL_PATH = Path(__file__).resolve().parent / "models" / "harvest_ridge_reference.json"
BASE_TEMP_C = 10.0


def _day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _model() -> dict[str, Any] | None:
    try:
        with MODEL_PATH.open("r", encoding="utf-8") as source:
            model = json.load(source)
        if not all(key in model for key in ("features", "mean", "scale", "coefficients", "intercept")):
            return None
        if not (len(model["features"]) == len(model["mean"]) == len(model["scale"]) == len(model["coefficients"])):
            return None
        return model
    except (OSError, ValueError, TypeError):
        return None


def _daily_rows(live_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Accept complete operational daily rows without stripping synthetic provenance."""
    output = []
    for row in live_data.get("days") or []:
        day = _day(row.get("day"))
        if not day or not row.get("complete"):
            continue
        output.append({
            "day": day,
            "mean_air_temp_c": _number(row.get("mean_air_temp_c")),
            "min_air_temp_c": _number(row.get("min_air_temp_c")),
            "max_air_temp_c": _number(row.get("max_air_temp_c")),
            "mean_air_hum_pct": _number(row.get("mean_air_hum_pct")),
            "mean_soil_temp_c": _number(row.get("mean_soil_temp_c")),
            "mean_soil_hum_pct": _number(row.get("mean_soil_hum_pct")),
            "synthetic": bool(row.get("synthetic_samples")),
        })
    return sorted(output, key=lambda row: row["day"])


def _features(story: dict[str, Any], live_data: dict[str, Any]) -> tuple[dict[str, float] | None, list[str], bool]:
    flags: list[str] = []
    cycle = story.get("crop_cycle") or {}
    daily = _daily_rows(live_data)
    synthetic = bool(cycle.get("synthetic")) or any(row["synthetic"] for row in daily)
    if synthetic:
        flags.append("Chu kỳ hoặc thiết bị phát telemetry được đánh dấu mô phỏng/synthetic.")
    if len(daily) < 7:
        flags.append(f"Telemetry live của farm có {len(daily)} ngày đủ mẫu; mô hình cần tối thiểu 7 ngày.")
        return None, flags, synthetic
    flags.append("Đầu vào lấy từ telemetry vận hành trong MongoDB; các dòng seed lịch sử cố định đã loại khỏi dự báo.")
    recent_coverage = _number(live_data.get("recent_coverage_pct"))
    if recent_coverage is not None and recent_coverage < 80:
        flags.append(f"Chỉ {recent_coverage:.1f}% số ngày trong tuần gần nhất có đủ mẫu.")
        return None, flags, synthetic
    cycle_coverage = _number(live_data.get("coverage_pct"))
    if cycle_coverage is not None and cycle_coverage < 80:
        flags.append(f"Độ phủ telemetry từ ngày đậu quả chỉ {cycle_coverage:.1f}% ({live_data.get('complete_days', 0)}/{live_data.get('possible_days', 0)} ngày); chưa thể tính GDD lũy kế đáng tin.")
        return None, flags, synthetic

    fields = ("mean_air_temp_c", "mean_air_hum_pct", "mean_soil_temp_c", "mean_soil_hum_pct")
    missing = [field for field in fields if _number(daily[-1].get(field)) is None]
    if missing:
        flags.append("Thiếu số đo cảm biến cần cho mô hình: " + ", ".join(missing) + ".")
        return None, flags, synthetic
    rolling_humidity = [row.get("mean_air_hum_pct") for row in daily[-7:]]
    if len(rolling_humidity) < 7 or any(value is None for value in rolling_humidity):
        flags.append("Thiếu độ ẩm không khí ở một hoặc nhiều ngày trong cửa sổ 7 ngày.")
        return None, flags, synthetic

    temperatures = [float(row["mean_air_temp_c"]) for row in daily if row["mean_air_temp_c"] is not None]
    gdd = [max(0.0, value - BASE_TEMP_C) for value in temperatures]
    if len(gdd) < 7:
        flags.append("Thiếu chuỗi nhiệt độ liên tục để tính GDD.")
        return None, flags, synthetic

    latest = daily[-1]
    fruit_set = _day(cycle.get("fruit_set_at")) or story.get("pollination_day")
    as_of = _day(latest.get("day"))
    if not fruit_set or not as_of:
        flags.append("Thiếu ngày đậu quả hoặc ngày mẫu gần nhất.")
        return None, flags, synthetic

    day_gdd = [max(0.0, float(row["mean_air_temp_c"]) - BASE_TEMP_C)
               for row in daily if row.get("mean_air_temp_c") is not None]
    current_temp = float(latest["mean_air_temp_c"])
    min_temp = _number(latest.get("min_air_temp_c"))
    max_temp = _number(latest.get("max_air_temp_c"))
    if min_temp is None or max_temp is None:
        flags.append("Thiếu biên nhiệt độ trong ngày gần nhất.")
        return None, flags, synthetic

    def avg(values: list[float]) -> float:
        return sum(values) / len(values) if values else 0.0

    feature_values = {
        "days_since_fruit_set": float(max(0, (as_of - fruit_set).days)),
        "cumulative_gdd": float(sum(day_gdd)),
        "daily_gdd": float(day_gdd[-1]),
        "mean_air_temp": current_temp,
        "temp_amplitude": float(max_temp - min_temp),
        "mean_air_hum": float(latest["mean_air_hum_pct"]),
        "mean_soil_temp": float(latest["mean_soil_temp_c"]),
        "mean_soil_hum": float(latest["mean_soil_hum_pct"]),
        "rolling_3d_temp": avg([float(row["mean_air_temp_c"]) for row in daily[-3:]]),
        "rolling_7d_temp": avg([float(row["mean_air_temp_c"]) for row in daily[-7:]]),
        "rolling_3d_gdd": avg(day_gdd[-3:]),
        "rolling_7d_gdd": avg(day_gdd[-7:]),
        "rolling_7d_hum": avg([float(row["mean_air_hum_pct"]) for row in daily[-7:]
                                if row.get("mean_air_hum_pct") is not None]),
    }
    freshness = _number(live_data.get("latest_freshness_minutes"))
    if freshness is None:
        flags.append("Chưa có timestamp telemetry live; chỉ có thể xem chuỗi lịch sử trong MongoDB.")
    elif freshness > 24 * 60:
        flags.append(f"Telemetry live mới nhất đã cũ {freshness / 60:.1f} giờ; dự báo dùng chuỗi lịch sử.")
    latest_complete_day = _day(live_data.get("latest_complete_day"))
    if latest_complete_day and (datetime.now(timezone.utc).date() - latest_complete_day).days > 2:
        flags.append("Ngày đủ mẫu gần nhất đã quá 2 ngày; không dùng để dự báo ML hiện tại.")
        return None, flags, synthetic
    if freshness is not None and freshness > 7 * 24 * 60:
        flags.append("Mẫu live quá cũ để dùng dự báo ML hiện tại.")
        return None, flags, synthetic
    return feature_values, flags, synthetic


def _predict_ridge(features: dict[str, float], model: dict[str, Any]) -> float:
    total = float(model["intercept"])
    for name, mean, scale, coefficient in zip(
            model["features"], model["mean"], model["scale"], model["coefficients"]):
        divisor = float(scale) or 1.0
        total += ((features[name] - float(mean)) / divisor) * float(coefficient)
    return total


def _gdd_fallback(story: dict[str, Any], live_data: dict[str, Any], flags: list[str], synthetic: bool) -> dict[str, Any]:
    cycle = story.get("crop_cycle") or {}
    target = _number(cycle.get("target_gdd"))
    if target is None:
        return {"status": "insufficient_data", "predicted_date": None, "window_start": None,
                "window_end": None, "confidence_label": None,
                "explanation": "Chưa có mô hình ML dùng được và chu kỳ chưa khai báo mục tiêu GDD; không tự suy đoán ngày.",
                "data_flags": flags, "synthetic": synthetic}

    daily = _daily_rows(live_data)
    cycle_coverage = _number(live_data.get("coverage_pct"))
    if cycle_coverage is not None and cycle_coverage < 80:
        flags.append(f"Độ phủ lịch sử từ ngày đậu quả chỉ {cycle_coverage:.1f}%; không dùng GDD một phần để tạo dự báo.")
        return {"status": "insufficient_data", "predicted_date": None, "window_start": None,
                "window_end": None, "confidence_label": None,
                "explanation": "Chưa đủ telemetry liên tục từ ngày đậu quả để ước tính ngày thu hoạch.",
                "data_flags": flags, "synthetic": synthetic}
    temps = [float(row["mean_air_temp_c"]) for row in daily if row.get("mean_air_temp_c") is not None]
    recent_gdd = [max(0.0, temp - BASE_TEMP_C) for temp in temps[-7:]]
    if len(recent_gdd) < 3 or sum(recent_gdd) <= 0:
        flags.append("Chưa đủ 3 ngày nhiệt độ hợp lệ để ước tính tốc độ GDD.")
        return {"status": "insufficient_data", "predicted_date": None, "window_start": None,
                "window_end": None, "confidence_label": None,
                "explanation": "Không thể ước tính GDD khi chuỗi cảm biến thiếu hoặc không hợp lệ.",
                "data_flags": flags, "synthetic": synthetic}

    fruit_set = _day(cycle.get("fruit_set_at")) or story.get("pollination_day")
    current = sum(max(0.0, float(row["mean_air_temp_c"]) - BASE_TEMP_C)
                  for row in daily if row.get("mean_air_temp_c") is not None
                  and (fruit_set is None or row["day"] >= fruit_set))
    remaining = max(0.0, target - current)
    rate = sum(recent_gdd) / len(recent_gdd)
    days = int(math.ceil(remaining / rate)) if rate else 0
    today = datetime.now(timezone.utc).date()
    predicted = today + timedelta(days=days)
    flags.append("Ước tính GDD dùng mục tiêu đã lưu trên chu kỳ; chưa phải mô hình ML.")
    return {"status": "gdd", "predicted_date": predicted.isoformat(),
            "window_start": (predicted - timedelta(days=3)).isoformat(),
            "window_end": (predicted + timedelta(days=3)).isoformat(),
            "confidence_label": None,
            "explanation": (f"Còn khoảng {remaining:.0f} °C·ngày đến mục tiêu GDD {target:.0f}; "
                            f"tốc độ trung bình 7 ngày gần nhất {rate:.1f} °C·ngày/ngày."),
            "data_flags": flags, "synthetic": synthetic}


def predict_harvest(story: dict[str, Any]) -> dict[str, Any]:
    """Predict harvest from a MongoDB harvest story; never invent missing inputs."""
    cycle = story.get("crop_cycle") or {}
    if not cycle or not story.get("pollination_day"):
        return {"status": "insufficient_data", "predicted_date": None, "window_start": None,
                "window_end": None, "confidence_label": None,
                "explanation": "Cần chu kỳ mùa vụ có ngày đậu quả được ghi nhận.",
                "data_flags": ["Chưa có hồ sơ chu kỳ hợp lệ."], "synthetic": False}

    try:
        from service.mongodb_showcase import load_live_harvest_inputs
        live_data = load_live_harvest_inputs(
            str(cycle.get("farm_key") or story.get("farm_key") or ""),
            cycle.get("fruit_set_at"),
            prediction_demo_id=cycle.get("prediction_demo_id"),
            prediction_node_id=cycle.get("prediction_node_id"),
            prediction_node_ids=cycle.get("prediction_node_ids"),
            operational_farm_stream=cycle.get("prediction_input_mode") == "operational_farm",
        )
    except Exception as exc:
        return {"status": "insufficient_data", "predicted_date": None, "window_start": None,
                "window_end": None, "confidence_label": None,
                "explanation": "Không đọc được telemetry live từ MongoDB.",
                "data_flags": [f"Nguồn dự báo chưa truy cập được ({type(exc).__name__})."],
                "synthetic": bool(cycle.get("synthetic"))}

    features, flags, synthetic = _features(story, live_data)
    model = _model()
    if features is None:
        return _gdd_fallback(story, live_data, flags, synthetic)
    if model is None:
        flags.append("Chưa có artifact mô hình Ridge; cần huấn luyện/xuất mô hình trước.")
        return _gdd_fallback(story, live_data, flags, synthetic)

    try:
        raw_days = _predict_ridge(features, model)
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        flags.append("Đặc trưng từ telemetry không khớp phiên bản mô hình.")
        return _gdd_fallback(story, live_data, flags, synthetic)

    if not math.isfinite(raw_days):
        flags.append("Mô hình trả về kết quả không hợp lệ.")
        return _gdd_fallback(story, live_data, flags, synthetic)

    days = max(0, int(round(raw_days)))
    today = datetime.now(timezone.utc).date()
    predicted = today + timedelta(days=days)
    early = _day(story.get("harvest_early"))
    late = _day(story.get("harvest_late"))
    flags.append("Mô hình tham khảo học từ bộ dữ liệu tạo sinh trong repo; chưa hiệu chuẩn bằng ngày thu hoạch thật của SMIOT.")
    flags.append("Khoảng ngày là lịch tham khảo đã lưu theo chu kỳ, không phải khoảng tin cậy của mô hình.")
    if early and late:
        start, end = early, late
    else:
        start, end = predicted - timedelta(days=4), predicted + timedelta(days=4)
    explanation = (f"Ridge hồi quy ước tính còn {days} ngày. Đầu vào lấy từ chuỗi nhiệt độ, độ ẩm không khí/đất "
                   "và GDD theo ngày của lô trong MongoDB.")
    return {"status": "ml", "predicted_date": predicted.isoformat(),
            "window_start": start.isoformat(), "window_end": end.isoformat(),
            "confidence_label": None, "explanation": explanation,
            "data_flags": flags, "synthetic": synthetic, "model_name": model.get("model_name", "Ridge")}
