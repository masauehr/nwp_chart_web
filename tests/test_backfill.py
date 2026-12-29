"""取り逃した初期値の後追い（update_latest.missed_inits）の単体テスト（ネットワーク不使用）"""
import sys
import unittest
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import update_latest  # noqa: E402

LATEST = datetime(2026, 12, 28, 18)


def args(**kw):
    return Namespace(**{"max_ft": 72, "init_hours": [0, 12, 18], "backfill_hours": 24, **kw})


class Backfill(unittest.TestCase):
    def run_missed(self, model, built=(), incomplete=(), **kw):
        with mock.patch.object(update_latest, "is_built", lambda m, s, f, i: s in built), \
             mock.patch.object(update_latest.nwp_data, "is_complete",
                               lambda m, d, f, i: f"{d:%Y%m%d%H}" not in incomplete):
            return update_latest.missed_inits(model, LATEST, args(**kw), 3)

    def test_skipped_init_is_found(self):
        got = self.run_missed("gsm", built=("2026122800", "2026122718"))
        self.assertEqual(got, [("2026122812", 72)])

    def test_incomplete_init_is_skipped(self):
        got = self.run_missed("gsm", built=("2026122800", "2026122718"), incomplete=("2026122812",))
        self.assertEqual(got, [])

    def test_msm_18utc_is_39h(self):
        got = self.run_missed("msm", built=("2026122812", "2026122800"))
        self.assertEqual(got, [("2026122718", 39)])

    def test_public_models_and_zero_hours_are_ignored(self):
        self.assertEqual(self.run_missed("ecmwf"), [])
        self.assertEqual(self.run_missed("gsm", backfill_hours=0), [])


if __name__ == "__main__":
    unittest.main()
