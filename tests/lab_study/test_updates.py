"""updates.py 的离线测试：不联网，用假的标签列表。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lab_study import updates
from lab_study.updates import CACHE_NAME, CHECK_INTERVAL_SECONDS, OPT_OUT_NAME, latest_tag, refresh, update_notice

REFS = (
    "003ecfdc refs/heads/v9.9.9\n003e27f2 refs/tags/v0.2.0\n00418fcd refs/tags/v0.2.0^{}\n"
    "003eaaaa refs/tags/v0.10.0\n003ebbbb refs/tags/v0.9.0\n003ecccc refs/tags/v1.0.0-rc.1\n0000"
)


class UpdatesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"

    def refresh(self, now, **fetch):
        with mock.patch.object(updates, "fetch_latest", **fetch) as fetched:
            refresh(self.home, now)
        return fetched.call_count

    def test_latest_tag_compares_numbers_and_skips_branches_and_prereleases(self):
        self.assertEqual(latest_tag(REFS), "0.10.0")
        self.assertIsNone(latest_tag("<html>login</html>"))

    def test_checks_at_most_once_a_day(self):
        self.assertEqual(self.refresh(1000, return_value="0.4.0"), 1)
        self.assertEqual(self.refresh(1000 + CHECK_INTERVAL_SECONDS - 1, return_value="0.5.0"), 0)
        self.assertEqual(self.refresh(1000 + CHECK_INTERVAL_SECONDS, return_value="0.5.0"), 1)
        self.assertEqual(update_notice(self.home, "0.3.0")["latest"], "0.5.0")

    def test_failure_keeps_last_result_and_waits_a_day(self):
        self.refresh(1000, return_value="0.4.0")
        later = 1000 + CHECK_INTERVAL_SECONDS
        self.assertEqual(self.refresh(later, side_effect=OSError("offline")), 1)
        self.assertEqual(self.refresh(later + 1, return_value="0.5.0"), 0)
        self.assertEqual(update_notice(self.home, "0.3.0")["latest"], "0.4.0")

    def test_notice_only_when_newer(self):
        self.assertIsNone(update_notice(self.home, "0.3.0"))  # 还没查过
        self.refresh(1000, return_value="0.4.0")
        self.assertEqual(update_notice(self.home, "0.3.0")["current"], "0.3.0")
        for current in ("0.4.0", "0.10.0", "dev"):
            self.assertIsNone(update_notice(self.home, current))

    def test_opt_out_stops_network_and_notice(self):
        self.refresh(1000, return_value="0.4.0")
        (self.home / OPT_OUT_NAME).touch()
        self.assertEqual(self.refresh(1000 + 2 * CHECK_INTERVAL_SECONDS, return_value="0.5.0"), 0)
        self.assertIsNone(update_notice(self.home, "0.3.0"))

    def test_broken_cache_is_ignored(self):
        self.home.mkdir()
        for content in ("not json", "[]", json.dumps({"checked_at": "x", "latest": "1.0.0; rm -rf"})):
            (self.home / CACHE_NAME).write_text(content, encoding="utf-8")
            self.assertIsNone(update_notice(self.home, "0.3.0"))
        self.assertEqual(self.refresh(1000, return_value="0.4.0"), 1)


if __name__ == "__main__":
    unittest.main()
