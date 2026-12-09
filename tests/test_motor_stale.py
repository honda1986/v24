"""モーター純度が古いときは予想を止めず、空欄で予想する（2026-12-09〜。Kファイルが 403 で取れないため）"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import yosou as Y   # noqa: E402


class TestLoadMotor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "latest.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, days_ago, values=None):
        d = (datetime.now(Y.OF.JST).date() - timedelta(days=days_ago)).strftime("%Y%m%d")
        with open(self.path, "w") as f:
            json.dump({"date": d, "values": values if values is not None else {"4531": 0.01}}, f)

    def test_新しければそのまま(self):
        self.write(1)
        self.assertEqual(Y.load_motor(self.path), {"4531": 0.01})

    def test_古ければ空欄で続ける(self):
        self.write(22)
        self.assertEqual(Y.load_motor(self.path), {})

    def test_空なら止める(self):
        self.write(1, values={})
        with self.assertRaises(SystemExit):
            Y.load_motor(self.path)


if __name__ == "__main__":
    unittest.main()
