from agent.telemetry_reconcile import summarize_sequences
from unittest.mock import Mock, patch


def test_replay_audit_distinguishes_complete_and_missing_samples():
    complete = summarize_sequences([{"sequence": 7}, {"sequence": 8},
                                    {"sequence": 8}, {"sequence": 9}], 7, 9)
    assert complete == {"expected": 3, "stored": 3, "missing_count": 0,
                        "missing_sequences": [], "complete": True}

    incomplete = summarize_sequences([{"sequence": 7}, {"sequence": 9}], 7, 9)
    assert incomplete["missing_sequences"] == [8]
    assert incomplete["complete"] is False


def test_mongo_telemetry_skips_qos1_redelivery_but_finishes_partial_sample():
    from service import auth

    telemetry = Mock()
    telemetry.find_one.side_effect = [None, {"_id": "already-stored"}]
    source = {"message_id": "device:boot:7"}
    with patch.object(auth, "_ts_collection", return_value=telemetry):
        auth._telemetry_doc("greenhouse_a", "telemetry_node", "node",
                            {"soil_hum": 40}, {"node_id": 1}, source)
        auth._telemetry_doc("greenhouse_a", "telemetry_node", "node",
                            {"soil_hum": 40}, {"node_id": 1}, source)
    assert telemetry.insert_one.call_count == 1
    identity = telemetry.find_one.call_args.args[0]
    assert identity["meta.node_id"] == 1
    assert identity["source.message_id"] == "device:boot:7"
