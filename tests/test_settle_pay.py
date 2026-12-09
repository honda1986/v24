"""Kファイルが無い日は、公式の払戻金一覧で結果を入れる（settle.parse_pay / official_kmap）。外には触らない"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import settle as S   # noqa: E402

# 払戻金一覧の形（1行に 組番のセル → ¥金額のリンク。リンク先に rno と jcd）を写した見本
HTML = """<table><tbody>
<tr><td>平和島</td><td>1R</td><td>125</td><td><a href="/owpc/pc/race/raceresult?rno=1&amp;jcd=04&amp;hd=20261208">¥2,730</a></td><td>3</td></tr>
<tr><td>平和島</td><td>2R</td><td>634</td><td><a href="/owpc/pc/race/raceresult?rno=2&amp;jcd=04&amp;hd=20261208">¥41,250</a></td><td>98</td></tr>
<tr><td>大村</td><td>12R</td><td>123</td><td><a href="/owpc/pc/race/raceresult?rno=12&jcd=24&hd=20261208">¥890</a></td><td>1</td></tr>
<tr><td>大村</td><td>11R</td><td>特払い</td><td><a href="/owpc/pc/race/raceresult?rno=11&jcd=24&hd=20261208">結果</a></td></tr>
</tbody></table>"""


class TestParsePay(unittest.TestCase):
    def test_組と払戻(self):
        m = S.parse_pay(HTML)
        self.assertEqual(m[(4, 1)], ("1-2-5", 2730.0))
        self.assertEqual(m[(4, 2)], ("6-3-4", 41250.0))
        self.assertEqual(m[(24, 12)], ("1-2-3", 890.0))
        self.assertNotIn((24, 11), m)          # 組・金額が無い行は入れない（結果待ちのまま）

    def test_取れなければ_None(self):
        self.assertIsNone(S.parse_pay("<html></html>") or None)


class TestSettleFallback(unittest.TestCase):
    """Kファイルが無い日の買い目に、公式の払戻金一覧で結果が入る"""

    def setUp(self):
        import json
        import tempfile
        self.tmp = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        h = {"days": [{"date": "20261208", "picks": [
            {"jcd": 4, "rno": 1, "buys": [{"combo": "1-2-5"}], "cost": 100, "hit": None},
            {"jcd": 4, "rno": 2, "buys": [{"combo": "1-2-3"}], "cost": 100, "hit": None},
            {"jcd": 24, "rno": 11, "buys": [{"combo": "1-2-3"}], "cost": 100, "hit": None}]}]}
        with open("history.json", "w", encoding="utf-8") as f:
            json.dump(h, f)
        self.old = (S.kmap, S.official_kmap, S.rawmap, sys.argv)
        S.kmap = lambda kdir, date: None                       # Kファイルは無い
        S.official_kmap = lambda date: S.parse_pay(HTML)
        S.rawmap = lambda rawdir, date: None
        sys.argv = ["settle.py", "--kfile", "none", "--raw", "none"]

    def tearDown(self):
        import shutil
        S.kmap, S.official_kmap, S.rawmap, sys.argv = self.old
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_結果が入る(self):
        import json
        S.main()
        with open("history.json", encoding="utf-8") as f:
            ps = json.load(f)["days"][0]["picks"]
        self.assertEqual((ps[0]["hit"], ps[0]["ret"]), (True, 2730.0))
        self.assertEqual((ps[1]["hit"], ps[1]["ret"]), (False, 0.0))
        self.assertIsNone(ps[2]["hit"])                     # 一覧に無いレースは結果待ちのまま


if __name__ == "__main__":
    unittest.main()
