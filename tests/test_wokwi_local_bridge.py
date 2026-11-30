import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace


def load_bridge():
    path = Path(__file__).resolve().parents[1] / 'scripts' / 'wokwi_mqtt_bridge.py'
    spec = importlib.util.spec_from_file_location('local_wokwi_bridge_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_clear_requires_readback_and_never_clears_on_ack_alone():
    module = load_bridge()
    calls = []
    module._publish_wokwi_visual = lambda *args: calls.append(args) or True
    payload = dict(farm_key='greenhouse_a', command_id='clear-1', synthetic=True,
                   action='CLEAR', ledger_state='acknowledged')
    def send():
        module.on_local_message(None, None, SimpleNamespace(payload=json.dumps(payload).encode()))
    send()
    assert calls == []
    payload['ledger_state'] = 'verified'
    send()
    assert calls == []
    payload['verification'] = dict(virtual_pump_outputs_off=True, sample_count=3,
                                    sample_freshness_seconds=20)
    send()
    send()
    assert len(calls) == 1
    assert calls[0][1] == 'CLEAR'


def test_different_farm_or_non_synthetic_cannot_drive_demo_led():
    module = load_bridge()
    calls = []
    module._publish_wokwi_visual = lambda *args: calls.append(args) or True
    for farm, synthetic in [('greenhouse_j', True), ('greenhouse_a', False)]:
        payload = dict(farm_key=farm, command_id='hold-1', synthetic=synthetic,
                       action='HOLD', ledger_state='acknowledged')
        module.on_local_message(None, None, SimpleNamespace(payload=json.dumps(payload).encode()))
    assert calls == []


def test_invalid_sensor_values_are_rejected():
    import pytest
    module = load_bridge()
    readings = dict(at=29, ah=75, st=26, sh=40, sec=1.2)
    payload = dict(farm_key='greenhouse_a', id6=dict(node1=readings, node2={**readings, 'sh': float('nan')}))
    with pytest.raises(ValueError):
        module.validate_telemetry(payload)
