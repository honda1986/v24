"""history.json の安全な読み書き（2026-12-30 に記録が1日だけになった件）"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

V24 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, V24)
import history_io as HIO   # noqa: E402
import runner              # noqa: E402


def doc(n, pad=0):
    return {"days": [{"date": f"202611{d:02d}", "picks": [{"jcd": 1, "rno": d, "hit": None}], "skipped": {},
                      "races": [], "x": "あ" * pad} for d in range(1, n + 1)], "updated": "2026-11-30T00:00:00"}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name
        self.path = os.path.join(self.dir, "history.json")
        self.logs = []

    def git(self, *a):
        subprocess.run(["git", "-C", self.dir, "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)

    def commit(self, text, msg="c"):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)
        if not os.path.isdir(os.path.join(self.dir, ".git")):
            self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def put(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)


class TestRead(Base):
    def test_初回は空(self):
        t = time.time()
        self.assertEqual(HIO.read(self.path), {})
        self.assertLess(time.time() - t, 2)          # git にも無ければ待たない

    def test_書きかけは待って読む(self):
        s = json.dumps(doc(5))
        self.put(s[:40])
        threading.Timer(0.6, lambda: self.put(s)).start()
        self.assertEqual(HIO.ndays(HIO.read(self.path, wait=5)), 5)

    def test_壊れていたら直近の正常な版(self):
        self.commit(json.dumps(doc(3)))
        self.commit(json.dumps(doc(4)))
        self.commit(json.dumps(doc(1)) + "\0" * 50)   # 12/30 の朝と同じ壊れ方が commit されている
        j = HIO.read(self.path, wait=0.3, log=self.logs.append)
        self.assertEqual(HIO.ndays(j), 4)
        self.assertTrue(os.path.exists(self.path + ".bad"))
        self.assertIn("★", self.logs[0])

    def test_消えた瞬間も空とみなさない(self):              # git reset --hard の途中
        self.commit(json.dumps(doc(3)))
        os.unlink(self.path)
        self.assertEqual(HIO.ndays(HIO.read(self.path, wait=0.3, log=self.logs.append)), 3)

    def test_gitが無くて壊れていたら残して空(self):
        self.put("{こわれ")
        self.assertEqual(HIO.read(self.path, wait=0.2, log=self.logs.append), {})
        self.assertTrue(os.path.exists(self.path + ".bad"))


class TestWrite(Base):
    def test_書いている途中は見えない(self):
        """同時に書き続けても、読む側はいつでも正常な版を見る（前の書き方ならここで失敗する）"""
        HIO.write(self.path, doc(20, 2000))
        stop, bad, n = threading.Event(), [], [0]

        def reader():
            while not stop.is_set():
                try:
                    with open(self.path, encoding="utf-8") as f:
                        assert HIO.ndays(json.loads(f.read())) in (20, 21)
                    n[0] += 1
                except Exception as e:
                    bad.append(repr(e)[:80])
        t = threading.Thread(target=reader)
        t.start()
        for i in range(60):
            HIO.write(self.path, doc(20 + i % 2, 2000))
        stop.set()
        t.join()
        self.assertEqual(bad, [])
        self.assertGreater(n[0], 5)
        self.assertEqual(os.listdir(self.dir), ["history.json"])      # 別名のファイルは残らない

    def test_ほかが開いていたら待つ(self):                 # Windows の PermissionError
        real, calls = os.replace, []

        def busy(a, b):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("使用中")
            real(a, b)
        with mock.patch.object(HIO.os, "replace", busy):
            HIO.write(self.path, doc(2))
        self.assertEqual((len(calls), HIO.ndays(HIO.read(self.path))), (3, 2))


class TestGuard(Base):
    """runner.save の直前: 日数が減った・壊れた記録を commit しない"""
    def setUp(self):
        super().setUp()
        for f in ("merge_history.py", "history_io.py"):
            with open(os.path.join(V24, f), encoding="utf-8") as a, open(os.path.join(self.dir, f), "w", encoding="utf-8") as b:
                b.write(a.read())
        self.commit(json.dumps(doc(5)))

    def test_減っていたら足し戻す(self):
        new = {"days": [{"date": "20261106", "picks": [{"jcd": 2, "rno": 9, "hit": None}], "skipped": {}, "races": []}]}
        self.put(json.dumps(new))
        runner.guard_history(self.dir, self.logs.append)
        j = HIO.read(self.path)
        self.assertEqual([d["date"] for d in j["days"]], [f"202611{d:02d}" for d in range(1, 7)])   # 過去5日＋今日
        self.assertIn("★", self.logs[0])

    def test_壊れていたら直前の版(self):
        self.put(json.dumps(doc(1)) + "\0\0")
        runner.guard_history(self.dir, self.logs.append)
        self.assertEqual(HIO.ndays(HIO.read(self.path)), 5)

    def test_ふだんは何もしない(self):
        s = json.dumps(doc(6))
        self.put(s)
        runner.guard_history(self.dir, self.logs.append)
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), s)
        self.assertEqual(self.logs, [])

    def test_リモートが壊れていても過去が残る(self):          # merge_history の土台
        self.commit(json.dumps(doc(1)) + "\0" * 9)
        mine = os.path.join(self.dir, "mine.json")
        with open(mine, "w") as f:
            json.dump({"days": [{"date": "20261107", "picks": [], "races": []}]}, f)
        subprocess.run([sys.executable, "merge_history.py", mine, "history.json"], cwd=self.dir, check=True, capture_output=True)
        self.assertEqual(HIO.ndays(HIO.read(self.path)), 6)


if __name__ == "__main__":
    unittest.main()
