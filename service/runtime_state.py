"""Shared in-process device state, independent of NiceGUI imports."""
import time

state = {
    "system_last_seen": 0,
    "system_is_active": False,
    "gateway_read_state": "loading",
    # UNKNOWN until a real sample is seen in MongoDB (never assume ONLINE).
    "node1_status": "UNKNOWN",
    "node1_air_temp": 30.3,
    "node1_air_hum": 65.3,
    "node1_soil_temp": 26.0,
    "node1_soil_hum": 50.0,
    "node1_ec": 1.4,
    "node1_updated": "11:23:15",

    "node2_status": "UNKNOWN",
    "node2_air_temp": 37.5,
    "node2_air_hum": 65.1,
    "node2_soil_temp": 35.7,
    "node2_soil_hum": 38.2,
    "node2_ec": 280,
    "node2_updated": "14:08:28",

    "flow_line1": 0,
    "flow_line2": 0,
    "flow_total": 18.33,
    "flow_updated": "10:48:34",
    "flow_serial": "1560",

    # EC & pH Sensor Cards State
    "ec_val": 0.0,
    "ec_v": 0.0,
    "ec_raw": 0,
    "ec_online": 1,
    "ec_updated": "Chưa cập nhật",

    "ph_val": 7.0,
    "ph_mv": 0.0,
    "ph_raw": 0,
    "ph_online": 1,
    "ph_updated": "Chưa cập nhật",

    "weather_city": "Thành phố Hồ Chí Minh",
    "weather_lat": "10.86",
    "weather_lng": "106.81",
    "weather_10h_temp": 33.1,
    "weather_10h_rain": 50,
    "weather_11h_temp": 33.7,
    "weather_11h_rain": 49,
    "weather_12h_temp": 33.7,
    "weather_12h_rain": 50,
    "weather_solar": 6401,
    "weather_eto": 5.74,

    "ai_water_suggest": None,  # None = chưa có dữ liệu/AI lỗi (khác 0 ml hợp lệ)
    "ai_status": "no_data",  # ok | no_water | no_data | provider_error
    "ai_reason": "",
    "van_status": 0,  # 0: Không tưới, 1: Tưới
    "ai_time": "",  # rỗng = chưa nhận dự đoán nào từ AI (không dùng giờ giả)

    # Inverter State
    "inv_online": 0,
    "inv_status": 0,
    "inv_hz": 0.0,
    "inv_p_set": 0.0,
    "inv_p_cur": 0.0,
    "inv_v_out": 0.0,
    "inv_i_out": 0.0,
    "inv_v_in": 0.0,
    "inv_i_in": 0.0,
    "inv_kp": 0.0,
    "inv_ki": 0.0,
    "inv_kd": 0.0,
    "inv_updated": "",
    "inv_has_started": False,
    "ph_value": 7.0,
}
