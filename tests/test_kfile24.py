"""Kファイルが無い日のモーター純度の材料を、公式の出走表と直前情報から作る（kfile24.py / motor.py --kfile2）"""
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import kfile24 as K   # noqa: E402
import motor as M     # noqa: E402

HTML = open(os.path.join(HERE, "fixtures", "racelist_20261017_19_9.html"), encoding="utf-8").read()


class TestBuild(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old = (K.OUT, K.OC.fetch, K.BI.fetch)
        K.OUT = os.path.join(self.tmp, "kfile24")
        K.OC.fetch = lambda d, j, r, tries=3: HTML if j == 19 else None        # 下関だけ開催
        K.BI.fetch = lambda d, j, r: {"tenji": {1: 6.71, 2: 6.80, 3: 6.75, 4: 6.77, 5: 6.70, 6: 6.83}}

    def tearDown(self):
        K.OUT, K.OC.fetch, K.BI.fetch = self.old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_枠_登録番号_モーター_展示タイム(self):
        self.assertEqual(K.build("20261216", log=lambda m: None), 12)
        with gzip.open(os.path.join(K.OUT, "20261216.json.gz"), "rt") as f:
            d = json.load(f)
        e = d["races"][0]["entries"]
        self.assertEqual(d["races"][0]["jcd"], 19)
        self.assertEqual([(x["lane"], x["toban"], x["motor"], x["tenji"]) for x in e[:2]],
                         [(1, 4531, 52, 6.71), (2, 3976, 30, 6.80)])

    def test_無い日だけ新しい順(self):
        kdir = os.path.join(self.tmp, "kfile")
        os.makedirs(kdir)
        open(os.path.join(kdir, "20261215.json.gz"), "w").close()
        os.makedirs(K.OUT)
        open(os.path.join(K.OUT, "20261214.json.gz"), "w").close()
        self.assertEqual(K.missing(kdir, 4, today=date(2026, 12, 17)), ["20261216", "20261213"])


class TestMotorLoad(unittest.TestCase):
    """motor.py は Kファイルの無い日に kfile24 を読む。同じ日は Kファイルを使う"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.k, self.k2 = os.path.join(self.tmp, "kfile"), os.path.join(self.tmp, "kfile24")
        os.makedirs(self.k)
        os.makedirs(self.k2)
        ent = lambda m: [{"lane": i, "toban": 4000 + i, "motor": m + i, "tenji": 6.8} for i in range(1, 7)]
        for d, path, m in (("20261117", self.k, 10), ("20261118", self.k2, 20), ("20261117", self.k2, 90)):
            with gzip.open(os.path.join(path, f"{d}.json.gz"), "wt") as f:
                json.dump({"date": d, "races": [{"jcd": 4, "rno": 1, "entries": ent(m)}]}, f)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_両方を読む(self):
        recs = M.load(self.k, 400, self.k2)
        self.assertEqual([(r[0], r[2][0]) for r in recs], [("20261117", 11), ("20261118", 21)])
        self.assertEqual(len(M.load(self.k, 400)), 1)                  # kdir2 が無ければ前と同じ


if __name__ == "__main__":
    unittest.main()
