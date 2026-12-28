"""form.py / res24.py（§44-3: 前節・今節の相手と枠を加味した成績）"""
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import features as F   # noqa: E402
import form as FM      # noqa: E402
import res24 as R24    # noqa: E402

FLAT = [10.0] * 120     # どの組も同じ → 市場の3着内確率は全艇 0.5


def wgz(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(obj, f)


class TestQ3(unittest.TestCase):
    def test_flat(self):
        np.testing.assert_allclose(FM.q3_from_odds(FLAT), [0.5] * 6)

    def test_favorite(self):
        o = [100.0] * 120
        for i, c in enumerate(F.COMBOS):
            if c.startswith("1-"):
                o[i] = 2.0
        q3 = FM.q3_from_odds(o)
        self.assertAlmostEqual(q3.sum(), 3.0)
        self.assertGreater(q3[0], 0.9)

    def test_bad(self):
        self.assertIsNone(FM.q3_from_odds(None))
        self.assertIsNone(FM.q3_from_odds([10.0] * 119))
        self.assertIsNone(FM.q3_from_odds([0.0] + [10.0] * 119))


class TestRuns(unittest.TestCase):
    def test_kfile(self):
        kd = {"races": [{"jcd": 5, "rno": 1, "entries": [
            {"lane": 1, "toban": 4001, "chaku": "01"}, {"lane": 2, "toban": 4002, "chaku": "04"},
            {"lane": 3, "toban": 4003, "chaku": "F"}, {"lane": 4, "toban": 4004, "chaku": "K0"},
            {"lane": 5, "toban": 4005, "chaku": "03"}, {"lane": 6, "toban": 4006, "chaku": "06"}]}]}
        raw = {"races": [{"jcd": 5, "rno": 1, "odds": FLAT}]}
        got = {r[0]: r for r in FM.runs_kfile(kd, raw)}
        self.assertEqual(got[4001][:3], (4001, 5, 1))
        self.assertAlmostEqual(got[4001][3], 0.5)
        self.assertEqual(got[4002][:3], (4002, 5, 0))
        self.assertEqual(got[4003][2], None)          # F は数えない（節の区切りにだけ使う）
        self.assertEqual(got[4004][2], None)          # 欠場
        self.assertEqual(FM.runs_kfile(kd, {})[0][3], None)   # オッズが無い

    def test_res24(self):
        rd = {"races": [{"jcd": 5, "rno": 1, "toban": [4001, 4002, 4003, 4004, 4005, 4006],
                         "hit": "2-1-6", "odds": FLAT},
                        {"jcd": 5, "rno": 2, "toban": [4001, 0, 4003, 4004, 4005, 4006], "hit": "", "odds": None}]}
        got = FM.runs_res24(rd)
        self.assertEqual(len(got), 6)                 # 組の無いレースは捨てる
        self.assertEqual([r[2] for r in got], [1, 1, 0, 0, 0, 1])


class TestStyles(unittest.TestCase):
    """§48 スロー・ダッシュ別（直近365日の 3着内 − コースの平均）"""
    def test_split(self):
        c = FM.COURSE3
        dr = {20261220: [(4001, 5, 1, 0.5, 1), (4001, 5, 0, None, 4), (4002, 5, None, None, 2)],   # オッズが無くても数える・F は数えない
              20261219: [(4001, 5, 1, 0.5, 6), (4001, 5, 1, 0.5, 0)],                              # 進入が分からない走は数えない
              20251221: [(4001, 5, 1, 0.5, 3)],                                                    # 365日のいちばん古い日
              20251220: [(4001, 5, 1, 0.5, 3)]}                                                    # 外
        sd, nd = FM.styles(dr)
        self.assertEqual(nd, 3)
        self.assertEqual(sd["4001"][0::2], [2, 2])
        self.assertAlmostEqual(sd["4001"][1], (1 - c[0]) + (1 - c[2]), places=3)
        self.assertAlmostEqual(sd["4001"][3], (0 - c[3]) + (1 - c[5]), places=3)
        self.assertNotIn("4002", sd)
        self.assertEqual(FM.styles({}), ({}, 0))

    def test_course(self):
        kd = {"races": [{"jcd": 5, "rno": 1, "entries": [{"lane": 6, "toban": 4001, "chaku": "02", "course": 3},
                                                         {"lane": 1, "toban": 4002, "chaku": "01"}]}]}
        self.assertEqual([r[4] for r in FM.runs_kfile(kd, {})], [3, 0])      # 枠でなく進入
        rd = {"races": [{"jcd": 5, "rno": 1, "toban": [1, 2, 3, 4, 5, 6], "hit": "2-1-6", "odds": None}]}
        self.assertEqual([r[4] for r in FM.runs_res24(rd)], [1, 2, 3, 4, 5, 6])


class TestBlocks(unittest.TestCase):
    def test_split(self):
        dr = {20261201: [(4001, 5, 1, 0.5)], 20261202: [(4001, 5, 0, 0.5)],
              20261204: [(4001, 5, 1, 0.25)],                          # 2日あいても同じ場なら同じ節
              20261210: [(4001, 12, 0, 0.5), (4001, 12, None, None)],  # 別の場 → 新しい節
              20261220: [(4001, 12, 1, 0.5)]}                          # 同じ場でも10日あけば新しい節
        b = FM.blocks(dr)["4001"]
        self.assertEqual(len(b), 3)                   # 直近3節
        self.assertEqual(b[0][:4], [5, 20261201, 20261204, 3])
        self.assertAlmostEqual(b[0][4], 0.5 - 0.5 + 0.75)
        self.assertEqual(b[1][:4], [12, 20261210, 20261210, 1])
        self.assertEqual(b[2][:4], [12, 20261220, 20261220, 1])


class TestBuild(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def test_kfile_then_res24(self):
        k, raw, res = (os.path.join(self.d, x) for x in ("kfile", "raw", "res24"))
        wgz(f"{k}/20261117.json.gz", {"races": [{"jcd": 5, "rno": 1, "entries": [
            {"lane": b, "toban": 4000 + b, "chaku": f"0{b}"} for b in range(1, 7)]}]})
        wgz(f"{raw}/20261117.json.gz", {"races": [{"jcd": 5, "rno": 1, "odds": FLAT}]})
        wgz(f"{res}/20261118.json.gz", {"races": [{"jcd": 5, "rno": 3, "toban": [4006, 4005, 4004, 4003, 4002, 4001],
                                                  "hit": "1-2-3", "odds": FLAT}]})
        doc = FM.build(k, raw, res, end=date(2026, 11, 18), days=5)
        self.assertEqual(doc["date"], "20261118")
        self.assertEqual(doc["days"], 2)
        b = doc["racers"]["4006"]                     # 6着 → 翌日1号艇で1着（同じ節）
        self.assertEqual(b, [[5, 20261117, 20261118, 2, 0.0]])
        self.assertEqual(doc["racers"]["4001"], [[5, 20261117, 20261118, 2, 0.0]])

    def test_cover(self):
        dr = {d: [] for d in (20261210, 20261211, 20261212, 20261214, 20261215, 20261216)}
        self.assertEqual(FM.cover(dr), 7)             # 12/13 の1日だけの休みはつなぐ
        dr = {d: [] for d in (20261201, 20261214, 20261215, 20261216)}
        self.assertEqual(FM.cover(dr), 3)             # 2日以上あいたらそこまで
        self.assertEqual(FM.cover({}), 0)

    def test_empty(self):
        self.assertIsNone(FM.build(self.d, self.d, self.d, end=date(2026, 11, 18), days=3))


class TestRes24(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def test_missing(self):
        out = os.path.join(self.d, "res24")
        wgz(f"{out}/20261119.json.gz", {"races": []})
        self.assertEqual(R24.missing(date(2026, 11, 21), out, "20261118"), ["20261120", "20261118"])

    def test_build(self):
        kf = os.path.join(self.d, "kfile24")
        wgz(f"{kf}/20261220.json.gz", {"races": [{"jcd": 5, "rno": 1, "entries": [
            {"lane": b, "toban": 4000 + b} for b in range(1, 7)]}]})
        pay = {(5, 1): ("1-2-3", 890.0), (5, 2): ("3-1-2", 2000.0), (6, 1): ("1-3-2", 500.0)}
        cards = {(5, 2): [5001, 5002, 5003, 5004, 5005, 5006], (6, 1): None}
        out = os.path.join(self.d, "res24")
        n = R24.build("20261220", out=out, log=lambda m: None, kf24=kf,
                      pay_fn=lambda d: pay,
                      odds_fn=lambda d, j, r: FLAT if (j, r) == (5, 1) else None,
                      card_fn=lambda d, j, r: cards.get((j, r)))
        self.assertEqual(n, 2)                        # 登録番号が取れない 6場1R は捨てる
        with gzip.open(f"{out}/20261220.json.gz", "rt", encoding="utf-8") as f:
            doc = json.load(f)
        r = {(x["jcd"], x["rno"]): x for x in doc["races"]}
        self.assertEqual(r[(5, 1)]["toban"], [4001, 4002, 4003, 4004, 4005, 4006])
        self.assertEqual(r[(5, 1)]["odds"], FLAT)
        self.assertEqual(r[(5, 2)]["toban"], cards[(5, 2)])     # kfile24 に無いレースは出走表から
        self.assertIsNone(r[(5, 2)]["odds"])
        self.assertEqual(r[(5, 2)]["hit"], "3-1-2")

    def test_not_ready(self):
        self.assertIsNone(R24.build("20261220", out=self.d, log=lambda m: None, pay_fn=lambda d: None))


if __name__ == "__main__":
    unittest.main()
