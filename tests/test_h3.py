"""v23 の勝負を v24 の見立てで間引いたらの記録（h3.py、band_howto.md §39-3）。外には触らない"""
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import features as F    # noqa: E402
import h3 as H          # noqa: E402

DATE = "20261215"


def odds120():
    od = np.full(120, 100.0)
    for c, o in (("1-2-3", 5.0), ("1-2-4", 8.0), ("1-3-2", 10.0), ("2-1-3", 20.0)):
        od[F.CIX[c]] = o
    return [float(x) for x in od]


def race(rno, hit="1-2-3", pay=520, shobu=True, result=True, henkan=False):
    r = {"rno": rno, "shobu": shobu,
         "buy": [{"c": c, "p": 0.1, "o": 5.0, "w": 0.25, "y": 2500} for c in ("1-2-3", "1-2-4", "1-3-2", "2-1-3")]}
    if result:
        r["result"] = {"hit": hit, "pay": pay, "henkan": henkan, "cost": 10000, "ret": 13000}
    return r


class FakeProbs:
    """late.probs の代わり。q は オッズから、p24 は「1-2-3 と 1-3-2 だけ市場の1.2倍、ほかは0.9倍」"""

    def __call__(self, lanes, meta, odds, *mdl):
        q, q1 = F.market_probs(odds)
        p = q.copy()
        for i, c in enumerate(F.COMBOS):
            p[i] *= 1.2 if c in ("1-2-3", "1-3-2") else 0.9
        return q, q1, np.ones(6) / 6, p / p.sum()


class TestH3(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.days = os.path.join(self.tmp, "days")
        self.snap = os.path.join(self.tmp, "odds_snap")
        os.makedirs(self.days); os.makedirs(self.snap)
        self.old = H.L.probs
        H.L.probs = FakeProbs()

    def tearDown(self):
        H.L.probs = self.old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, races, rows=None, inputs=None, jcd=24):
        with open(os.path.join(self.days, f"{DATE}.json"), "w", encoding="utf-8") as f:
            json.dump({"date": DATE, "venues": [{"jcd": jcd, "races": races}]}, f)
        if rows is not None:
            with gzip.open(os.path.join(self.snap, f"{DATE}.json.gz"), "wt", encoding="utf-8") as f:
                json.dump({"date": DATE, "rows": rows, "inputs": inputs or []}, f)

    def run_(self):
        out = os.path.join(self.tmp, "h3.json")
        H.run(self.days, self.snap, out, frm=DATE, to=DATE, mdl=(None, None, None, None), log=lambda m: None)
        with open(out, encoding="utf-8") as f:
            return json.load(f)

    def test_払戻均等に1万円(self):
        od = odds120()
        b = H.alloc(["1-2-3", "1-2-4"], od)
        self.assertEqual(dict(b), {"1-2-3": 6200, "1-2-4": 3800})   # 1/5 : 1/8 = 8 : 5
        self.assertEqual(H.alloc([], od), [])

    def test_v24も割安な組だけ残して比べる(self):
        rows = [{"t": "10:01:00", "jcd": 24, "rno": 1, "left": 9, "odds": [1.0] * 120},     # 古い回は使わない
                {"t": "10:07:00", "jcd": 24, "rno": 1, "left": 3, "odds": odds120()},
                {"t": "10:08:00", "jcd": 24, "rno": 1, "left": 2, "x": {"win": [1] * 6}}]   # 他の賭式の行
        self.put([race(1)], rows, [{"jcd": 24, "rno": 1, "lanes": [], "meta": {}}])
        j = self.run_()
        self.assertEqual(j["sum"]["n"], 1)
        r = j["races"][0]
        self.assertEqual(r["t"], "10:07:00")
        self.assertEqual(r["keep"], ["1-2-3", "1-3-2"])
        self.assertGreaterEqual(r["pq"]["1-2-3"], 1.0)
        self.assertLess(r["pq"]["1-2-4"], 1.0)
        # 間引き: 1-2-3 と 1-3-2 に 1/5 : 1/10 → 6700 / 3300。1-2-3 が当たって 6700 × 520円 / 100円
        self.assertEqual(r["h3"], [10000, 6700 * 520 / 100])
        self.assertEqual(r["base"][0], sum(y for _, y in H.alloc(["1-2-3", "1-2-4", "1-3-2", "2-1-3"], odds120())))
        self.assertEqual(r["v23"], [10000.0, 13000.0])
        self.assertAlmostEqual(j["sum"]["h3"]["roi"], 6700 * 520 / 100 / 10000, places=4)

    def test_結果待ちと対象外(self):
        rows = [{"t": "10:07:00", "jcd": 24, "rno": r, "left": 3, "odds": odds120()} for r in (1, 2, 3)]
        inputs = [{"jcd": 24, "rno": r, "lanes": [], "meta": {}} for r in (1, 3)]
        self.put([race(1, result=False), race(2), race(3, henkan=True), race(4, shobu=False)], rows, inputs)
        j = self.run_()
        self.assertEqual(j["sum"]["n"], 0)
        self.assertEqual([x["rno"] for x in j["pending"]], [1])
        self.assertEqual({x["rno"]: x["why"] for x in j["missing"]}, {2: "v24 の判定が無い", 3: "返還あり"})

    def test_まとめが無い日と淡水(self):
        self.put([race(1)])
        j = self.run_()
        self.assertEqual(j["missing"][0]["why"], "判定時オッズのまとめが無い")
        self.put([race(1)], jcd=2)            # 戸田（淡水）は数えない
        self.assertEqual(self.run_()["missing"], [])

    def test_v23の記録が無ければ何もしない(self):
        out = os.path.join(self.tmp, "h3.json")
        self.assertIsNone(H.run(os.path.join(self.tmp, "nai"), self.snap, out, mdl=(None,) * 4, log=lambda m: None))
        self.assertFalse(os.path.exists(out))


if __name__ == "__main__":
    unittest.main()
