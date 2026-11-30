"""Phần nối pha agent vào web: khoá, lượt đã lưu, một lượt tại một thời điểm. Không mở mạng."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent import hunt, web_live


class WebLive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_record_without_id_gets_nothing(self):
        with mock.patch.object(web_live, "render_case_phase", side_effect=AssertionError("khong duoc ve")), \
                mock.patch.object(web_live, "_render_live", side_effect=AssertionError("khong duoc ve")):
            web_live.render_incident_agent({})

    def test_other_incidents_are_read_live(self):
        with mock.patch.object(web_live, "_render_live") as live, mock.patch.object(web_live, "RUNS_DIR", self.dir):
            web_live.render_incident_agent({"_id": "INC-KHAC"}, user="a")
        self.assertEqual(live.call_args.args[0], "INC-KHAC")

    def test_key_file_formats(self):
        path = self.dir / "k"
        for text, expected in (("API-KEY: abc123\nMODEL: x\n", "abc123"), ("k" * 30 + "\n", "k" * 30),
                               ("khong phai khoa\n", None), ("ngan\n", None), ("", None)):
            path.write_text(text, encoding="utf-8")
            self.assertEqual(web_live.read_key(path), expected, text)
        self.assertIsNone(web_live.read_key(self.dir / "khong-co"))

    def test_no_key_means_no_button(self):
        self.assertIsNone(web_live.searcher(self.dir / "khong-co", self.dir))
        self.assertIsNone(web_live.searcher(None, self.dir))

    def test_last_run_skips_failed_runs(self):
        good = {"steps": ["a"], "error": None, "accepted": {}}
        (self.dir / "tim-INC-1-20261128-100000.json").write_text(json.dumps(good), encoding="utf-8")
        (self.dir / "tim-INC-1-20261128-110000.json").write_text(json.dumps({**good, "error": "HTTP 503"}),
                                                                 encoding="utf-8")
        (self.dir / "tim-INC-1-20261128-120000.json").write_text("hong", encoding="utf-8")
        self.assertEqual(web_live.last_run(self.dir, "INC-1")["ran_at"], "10:00 28/11")
        self.assertIsNone(web_live.last_run(self.dir, "INC-2"))

    def test_one_search_per_incident_and_lock_is_released(self):
        (self.dir / "k").write_text("API-KEY: abcdefghijklmnopqrstuvwxyz", encoding="utf-8")
        search = web_live.searcher(self.dir / "k", self.dir)
        case = {"original": {"_id": "INC-1"}}
        seen = []

        def slow(*args):
            with self.assertRaises(RuntimeError):
                search(case, [])
            seen.append("mot luot")
            return {"steps": [], "error": None}

        with mock.patch.object(web_live.case_hunt, "hunt_case", side_effect=slow), \
                mock.patch.object(hunt, "chat_sender", return_value=None):
            out = search(case, [])
        self.assertEqual((seen, web_live._running), (["mot luot"], set()))
        self.assertIn("ran_at", out)
        saved = list(self.dir.glob("tim-INC-1-*.json"))[0].read_text(encoding="utf-8")
        self.assertNotIn("abcdefghijklmnop", saved)


if __name__ == "__main__":
    unittest.main()
