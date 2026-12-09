"""締切直前の判定を影でやって記録する（late.py、band_howto.md §38）。外には触らない"""
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import late as L        # noqa: E402
import snap_pack as P   # noqa: E402
import yosou as Y       # noqa: E402

DATE = "20261209"
LANES = [{"lane": i + 1, "cls_val": 2, "age": 30, "weight": 52, "f_count": 0, "avg_st": 0.16,
          "n_win": 5.0 + (0.6 if i == 0 else 0), "n_2ren": 0.3, "l_win": 5.0, "l_2ren": 0.3,
          "m_2ren": 0.35, "b_2ren": 0.35, "tok": 6.0, "srank": 10, "genten": 0, "nruns": 4,
          "st_setsu": 0.16, "c_win": None, "c_ren3": None, "c_st": None, "tenji": 6.8,
          "mot_pure": None, "toban": 4000 + i} for i in range(6)]
META = {"jcd": 24, "rno": 5, "day_no": 2, "n_days": 6, "is_final": 0, "wave": 2, "wind": 3, "wind_w": 5}


def odds120(seed=0):
    rng = np.random.default_rng(seed)
    return list(1.0 / (rng.dirichlet(np.ones(120) * 0.3) * 0.748))


class TestSchedule(unittest.TestCase):
    def test_ネット締切の90_60_30秒前と確定(self):
        plan = L.schedule(DATE, {"24": ["10:30"] + [None] * 0, "2": ["10:40"]})   # 2 は戸田（淡水）
        self.assertEqual({(p[1], p[3]) for p in plan}, {(24, 90), (24, 60), (24, 30), (24, -L.FINAL_AFTER)})
        t60 = [p[0] for p in plan if p[3] == 60][0]
        self.assertEqual(t60.strftime("%H:%M:%S"), "10:26:00")     # ネット締切 10:27 の60秒前


class TestRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old = (Y.SNAP_DIR, Y.CACHE_DIR, L.OF.fetch_odds, L.now_jst, L.results)
        Y.SNAP_DIR = os.path.join(self.tmp, "snap")
        Y.CACHE_DIR = os.path.join(self.tmp, "cache")
        os.makedirs(Y.CACHE_DIR)
        with open(os.path.join(Y.CACHE_DIR, f"close_{DATE}.json"), "w") as f:
            json.dump({"24": ["10:30", "11:00"]}, f)
        Y.snap_inputs(DATE, 24, 1, LANES, dict(META, rno=1))
        L.OF.fetch_odds = lambda date, jcd, rno, verbose=False: odds120(rno)
        L.results = lambda date: {"24-1": ["1-2-3", 1230.0]}

    def tearDown(self):
        Y.SNAP_DIR, Y.CACHE_DIR, L.OF.fetch_odds, L.now_jst, L.results = self.old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rows(self):
        with open(os.path.join(Y.SNAP_DIR, f"{DATE}_late.jsonl"), encoding="utf-8") as f:
            return [json.loads(x) for x in f]

    def test_60秒前に本番と同じ判定を記録する(self):
        L.now_jst = lambda: datetime(2026, 12, 9, 10, 26, 5, tzinfo=L.OF.JST)   # 1R の60秒前の5秒後
        L.run(DATE, once=True, log=lambda m: None)
        r = [x for x in self.rows() if x["rno"] == 1 and x["off"] == 60]
        self.assertEqual(len(r), 1)
        j = r[0]["judge"]
        self.assertNotIn("err", j)
        self.assertIn("buy", j)
        self.assertIsInstance(j["r1"], float)
        self.assertEqual(len(r[0]["odds"]), 120)
        # 90秒前は25秒より前に過ぎているので取らない（遅れた時点は飛ばす）
        self.assertFalse([x for x in self.rows() if x["off"] == 90])

    def test_確定オッズ(self):
        L.now_jst = lambda: datetime(2026, 12, 9, 10, 40, 30, tzinfo=L.OF.JST)  # 1R のネット締切の13分30秒後
        L.run(DATE, once=True, log=lambda m: None)
        r = [x for x in self.rows() if x["rno"] == 1 and x.get("final")]
        self.assertEqual(len(r), 1)
        self.assertNotIn("judge", r[0])

    def test_入力の無いレースは判定しない(self):
        L.now_jst = lambda: datetime(2026, 12, 9, 10, 56, 5, tzinfo=L.OF.JST)   # 2R の60秒前
        L.run(DATE, once=True, log=lambda m: None)
        r = [x for x in self.rows() if x["rno"] == 2 and x["off"] == 60]
        self.assertEqual(len(r), 1)
        self.assertNotIn("judge", r[0])


class TestPack(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        os.makedirs("snap")
        for name, rows in ((f"{DATE}.jsonl", [{"t": "10:20:00", "jcd": 24, "rno": 1, "left": 5, "odds": [1.0]}]),
                           (f"{DATE}_late.jsonl", [{"t": "10:26:00", "jcd": 24, "rno": 1, "off": 60, "odds": [1.0]}]),
                           (f"{DATE}_inputs.jsonl", [{"jcd": 24, "rno": 1, "lanes": [], "meta": {"a": 1}},
                                                     {"jcd": 24, "rno": 1, "lanes": [], "meta": {"a": 2}}])):
            with open(os.path.join("snap", name), "w") as f:
                f.write("\n".join(json.dumps(r) for r in rows) + "\n")

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_締切直前と入力もまとめる(self):
        P.pack(DATE)
        with gzip.open(os.path.join("odds_snap", f"{DATE}.json.gz"), "rt") as f:
            d = json.load(f)
        self.assertEqual((len(d["rows"]), len(d["late"]), len(d["inputs"])), (1, 1, 1))
        self.assertEqual(d["inputs"][0]["meta"], {"a": 2})           # 同じレースは最後のもの
        self.assertEqual(os.listdir("snap"), [])


if __name__ == "__main__":
    unittest.main()
