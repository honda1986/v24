"""v24 の帯を v23 の見立てで絞ったらの記録（h1.py、band_howto.md §39-4）。外には触らない"""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import h1 as H          # noqa: E402

DATE = "20261215"
TOP8 = [{"c": c, "p": p} for c, p in (("1-2-3", 0.18), ("1-3-2", 0.10), ("1-2-4", 0.08), ("1-4-2", 0.06),
                                      ("2-1-3", 0.05), ("1-3-4", 0.045), ("1-4-3", 0.04), ("1-2-5", 0.035))]


def pick(rno, buys, combo="1-2-3", pay=560.0, hit=True):
    return {"jcd": 24, "rno": rno, "buys": [{"combo": c, "q": q, "pq": 1.2} for c, q in buys],
            "combo": combo, "pay": pay, "hit": hit, "ret": 0.0, "cost": 100 * len(buys)}


class TestH1(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.days = os.path.join(self.tmp, "days")
        os.makedirs(self.days)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, picks, races23=None):
        with open(os.path.join(self.tmp, "history.json"), "w", encoding="utf-8") as f:
            json.dump({"days": [{"date": DATE, "picks": picks}]}, f)
        if races23 is not None:
            with open(os.path.join(self.days, f"{DATE}.json"), "w", encoding="utf-8") as f:
                json.dump({"venues": [{"jcd": 24, "races": races23}]}, f)

    def run_(self):
        out = os.path.join(self.tmp, "h1.json")
        H.run(self.days, os.path.join(self.tmp, "history.json"), out, frm=DATE, to=DATE, log=lambda m: None)
        with open(out, encoding="utf-8") as f:
            return json.load(f)

    def test_v23も割安な組だけ残す(self):
        self.put([pick(1, [("1-2-3", 0.15)]),                    # p23 0.18 / 0.15 = 1.2 → 残す（当たり）
                  pick(2, [("1-3-2", 0.12)], combo="1-3-2"),      # 0.10 / 0.12 = 0.83 → 外す（当たり）
                  pick(3, [("3-1-2", 0.13)], combo="6-5-4")],     # 上位8組の外（8番目 0.035 < 0.13）→ 外す
                 [{"rno": r, "combos": TOP8} for r in (1, 2, 3)])
        j = self.run_()
        b = {x["rno"]: x for x in j["bets"]}
        self.assertEqual(b[1]["pq23"], 1.2)
        self.assertTrue(b[1]["keep"])
        self.assertFalse(b[2]["keep"])
        self.assertIsNone(b[3]["pq23"])
        self.assertFalse(b[3]["keep"])
        s = j["sum"]
        self.assertEqual((s["base"]["bets"], s["base"]["hits"], s["base"]["ret"]), (3, 2, 1120.0))
        self.assertEqual((s["h1"]["bets"], s["h1"]["hits"], s["h1"]["ret"]), (1, 1, 560.0))
        self.assertAlmostEqual(s["h1"]["roi"], 5.6)

    def test_結果待ちと対象外(self):
        short = TOP8[:5]                                           # 上位8組がそろっていない → 分からない
        self.put([pick(1, [("1-2-3", 0.15)], hit=None, combo=None),
                  pick(2, [("2-3-1", 0.13)]),
                  pick(4, [("1-2-3", 0.15)])],                    # v23 にそのレースが無い
                 [{"rno": 2, "combos": short}])
        j = self.run_()
        self.assertEqual(j["sum"]["n"], 0)
        self.assertEqual([x["rno"] for x in j["pending"]], [1])
        self.assertEqual({x["rno"]: x["why"] for x in j["missing"]},
                         {2: "v23 の見立てが分からない", 4: "v23 の予想が無い"})

    def test_v23の日が無い(self):
        self.put([pick(1, [("1-2-3", 0.15)])])
        self.assertEqual(self.run_()["missing"][0]["why"], "v23 の予想が無い")

    def test_v23の記録が無ければ何もしない(self):
        out = os.path.join(self.tmp, "h1.json")
        self.assertIsNone(H.run(os.path.join(self.tmp, "nai"), "history.json", out, log=lambda m: None))
        self.assertFalse(os.path.exists(out))


if __name__ == "__main__":
    unittest.main()
