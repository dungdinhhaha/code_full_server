import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from service.w7_soil_agent import diagnose, schedule_is_blocked


class W7DiagnosisTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)

    def sample(self, node, value, seconds_ago=0, sequence=None, farm="greenhouse_a"):
        return {"farm_key": farm, "node_id": node, "soil_humidity_pct": value,
                "timestamp": self.now - timedelta(seconds=seconds_ago), "sequence": sequence}

    def diagnose(self, samples, **overrides):
        args = {"farm_key": "greenhouse_a", "node_id": 1, "baseline": 40,
                "wet_limit_pct": 70, "dry_limit_pct": 20, "irrigation_commanded": False,
                "water_flow_lpm": 0, "now": self.now}
        args.update(overrides)
        return diagnose(samples, **args)

    def test_wet_peer_correlated_blocks_schedule_for_farm(self):
        result = self.diagnose([self.sample(1, 82, 1, "a"), self.sample(1, 84, 0, "b"),
                                self.sample(2, 80, 1, "c")])
        self.assertEqual(result["classification"], "corroborated_wet")
        self.assertEqual(result["action"], "block_farm_schedule")

    def test_reads_from_other_farm_do_not_count_as_peer(self):
        result = self.diagnose([self.sample(1, 82, 1, "a"), self.sample(1, 84, 0, "b"),
                                self.sample(2, 80, 0, "c", farm="greenhouse_b")])
        self.assertEqual(result["classification"], "single_node_spike_unknown")

    def test_unknown_irrigation_state_does_not_claim_leak(self):
        result = self.diagnose([self.sample(1, 45, 1, "a"), self.sample(1, 46, 0, "b")],
                               irrigation_commanded=None, water_flow_lpm=2.0)
        self.assertNotEqual(result["classification"], "suspected_local_leak")

    def test_leak_requires_positive_flow_and_known_no_irrigation(self):
        result = self.diagnose([self.sample(1, 45, 1, "a"), self.sample(1, 46, 0, "b")],
                               irrigation_commanded=False, water_flow_lpm=2.0)
        self.assertEqual(result["classification"], "suspected_local_leak")

    def test_dry_recommendation_requires_three_distinct_consecutive_samples(self):
        two = self.diagnose([self.sample(1, 15, 2, "a"), self.sample(1, 14, 1, "b")])
        three = self.diagnose([self.sample(1, 15, 2, "a"), self.sample(1, 14, 1, "b"),
                               self.sample(1, 13, 0, "c")])
        self.assertNotEqual(two["classification"], "sustained_dry")
        self.assertEqual(three["classification"], "sustained_dry")

    def test_stale_or_missing_threshold_fails_safe(self):
        stale = self.diagnose([self.sample(1, 80, 600, "a"), self.sample(1, 81, 500, "b")])
        self.assertEqual(stale["classification"], "stale_or_insufficient")
        unknown = self.diagnose([self.sample(1, 45, 1, "a"), self.sample(1, 46, 0, "b")],
                                wet_limit_pct=None, dry_limit_pct=None)
        self.assertEqual(unknown["classification"], "threshold_profile_missing")

    def test_s2_spike_needs_synthetic_explicit_scenario(self):
        samples = [self.sample(1, 40, 1, "a"), self.sample(1, 88, 0, "b")]
        result = self.diagnose(samples, wet_limit_pct=None, dry_limit_pct=None,
                               scenario_code="S2", synthetic=True)
        self.assertEqual(result["classification"], "synthetic_sensor_spike")
        self.assertEqual(result["action"], "restore_scenario_profile")
        nonsynthetic = self.diagnose(samples, wet_limit_pct=None, dry_limit_pct=None,
                                     scenario_code="S2", synthetic=False)
        self.assertNotEqual(nonsynthetic["action"], "restore_scenario_profile")

    def test_interlock_is_opt_in_and_does_not_read_mongo_when_disabled(self):
        with patch.dict("os.environ", {"SMIOT_W7_AUTO_INTERLOCK": "false"}):
            with patch("service.mongodb_store.collection", side_effect=AssertionError("unexpected DB access")):
                self.assertFalse(schedule_is_blocked("greenhouse_a"))


if __name__ == "__main__":
    unittest.main()
