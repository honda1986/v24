#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runner.py の確かめ（GitHub にも競艇サイトにも触らない）

本物の git を使って、リモート役の空リポジトリと手元のクローンを作り、
仕様 §8 の項目をそのまま試す。
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import runner    # noqa: E402

V24 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sh(cwd, *args):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"{' '.join(args)}: {p.stderr}")
    return p.stdout


def write(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False)


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def day(date="20260920", picks=None, last_run="10:00", runs=1):
    return {"date": date, "picks": picks or [], "skipped": {},
            "runs": runs, "last_run": last_run}


def pick(jcd=24, rno=9, combo="2-1-4", hit=None):
    return {"jcd": jcd, "place": "大村", "rno": rno, "close": "15:00",
            "buys": [{"combo": combo}], "cost": 100, "hit": hit}


class Base(unittest.TestCase):
    """リモート役 + PC 役 + もう1台（GitHub の予備運転役）"""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.remote = os.path.join(self.dir, "remote.git")
        sh(self.dir, "git", "init", "-q", "--bare", "-b", "main", self.remote)

        self.pc = self.clone("pc")
        self.other = self.clone("other")

    def clone(self, name):
        path = os.path.join(self.dir, name)
        sh(self.dir, "git", "clone", "-q", self.remote, path)
        sh(path, "git", "config", "user.name", name)
        sh(path, "git", "config", "user.email", f"{name}@test")
        # merge_history.py を使うので、本物を置いておく
        shutil.copy2(os.path.join(V24, "merge_history.py"), path)
        shutil.copy2(os.path.join(V24, "history_io.py"), path)
        if not os.path.exists(os.path.join(path, "history.json")):
            write(os.path.join(path, "history.json"), {"days": []})
            os.makedirs(os.path.join(path, "state"), exist_ok=True)
            sh(path, "git", "add", "-A")
            sh(path, "git", "commit", "-q", "-m", "init")
            sh(path, "git", "push", "-q", "origin", "main")
        else:
            sh(path, "git", "pull", "-q", "origin", "main")
        return path

    def quiet(self, *a):
        pass


class TestIntegrate(Base):
    """取り込み（仕様 §8 の1つ目）"""

    def test_リモートにだけある通知済みは消えない(self):
        write(os.path.join(self.other, "state/notified_20260920.json"), ["24-9"])
        sh(self.other, "git", "add", "-A")
        sh(self.other, "git", "commit", "-q", "-m", "other")
        sh(self.other, "git", "push", "-q", "origin", "main")

        write(os.path.join(self.pc, "state/notified_20260920.json"), ["17-3"])
        runner.save(self.pc, "pc", self.quiet)

        got = read(os.path.join(self.pc, "state/notified_20260920.json"))
        self.assertEqual(sorted(got), ["17-3", "24-9"])

    def test_ローカルにだけある通知済みは消えない(self):
        write(os.path.join(self.pc, "state/notified_20260920.json"), ["17-3"])
        runner.save(self.pc, "pc", self.quiet)
        self.assertEqual(read(os.path.join(self.pc, "state/notified_20260920.json")),
                         ["17-3"])

    def test_settleが入れた結果は消えない(self):
        # リモート（motor が settle を流した後）に hit が入っている
        write(os.path.join(self.other, "history.json"),
              {"days": [day(picks=[pick(hit=1)])]})
        sh(self.other, "git", "add", "-A")
        sh(self.other, "git", "commit", "-q", "-m", "settle")
        sh(self.other, "git", "push", "-q", "origin", "main")

        # PC 側は同じレースを hit なしで持っている（yosou が書いた直後）
        write(os.path.join(self.pc, "history.json"),
              {"days": [day(picks=[pick(hit=None)], last_run="10:30")]})
        runner.save(self.pc, "pc", self.quiet)

        got = read(os.path.join(self.pc, "history.json"))["days"][0]
        self.assertEqual(got["picks"][0]["hit"], 1)        # 消えていない
        self.assertEqual(got["last_run"], "10:30")         # 新しいほうが残る

    def test_両方の日が残る(self):
        write(os.path.join(self.other, "history.json"),
              {"days": [day(date="20260919", picks=[pick(rno=1)])]})
        sh(self.other, "git", "add", "-A")
        sh(self.other, "git", "commit", "-q", "-m", "old")
        sh(self.other, "git", "push", "-q", "origin", "main")

        write(os.path.join(self.pc, "history.json"),
              {"days": [day(date="20260920", picks=[pick(rno=9)])]})
        runner.save(self.pc, "pc", self.quiet)

        dates = [d["date"] for d in read(os.path.join(self.pc, "history.json"))["days"]]
        self.assertEqual(dates, ["20260919", "20260920"])

    def test_cacheはローカルを残す(self):
        write(os.path.join(self.pc, "cache/card_20260920_24.json"), {"a": 1})
        runner.save(self.pc, "pc", self.quiet)
        self.assertTrue(os.path.exists(
            os.path.join(self.pc, "cache/card_20260920_24.json")))


class TestPush(Base):
    def test_pushできなくても何も消えない(self):
        write(os.path.join(self.pc, "state/notified_20260920.json"), ["24-9"])
        write(os.path.join(self.pc, "history.json"), {"days": [day()]})
        sh(self.pc, "git", "remote", "set-url", "origin",
           os.path.join(self.dir, "どこにもない.git"))

        runner.save(self.pc, "pc", self.quiet)       # 例外を出さない

        self.assertEqual(read(os.path.join(self.pc, "state/notified_20260920.json")),
                         ["24-9"])
        self.assertEqual(read(os.path.join(self.pc, "history.json"))["days"][0]["date"],
                         "20260920")

    def test_次の実行でpushされる(self):
        write(os.path.join(self.pc, "state/notified_20260920.json"), ["24-9"])
        sh(self.pc, "git", "remote", "set-url", "origin",
           os.path.join(self.dir, "どこにもない.git"))
        runner.save(self.pc, "pc", self.quiet)

        sh(self.pc, "git", "remote", "set-url", "origin", self.remote)
        write(os.path.join(self.pc, "state/notified_20260920.json"), ["24-9", "17-3"])
        self.assertEqual(runner.save(self.pc, "pc2", self.quiet), "push")

        sh(self.other, "git", "pull", "-q", "origin", "main")
        got = read(os.path.join(self.other, "state/notified_20260920.json"))
        self.assertEqual(sorted(got), ["17-3", "24-9"])

    def test_変更が無ければコミットしない(self):
        self.assertEqual(runner.save(self.pc, "pc", self.quiet), "変更なし")


class TestEncoding(Base):
    """文字コードと改行（仕様 §8 の4つ目・5つ目）"""

    def test_日本語が化けない(self):
        d = day(picks=[pick()])
        d["picks"][0]["place"] = "びわこ"
        d["picks"][0]["note"] = "大村・宮島 — 波0〜2cm"
        write(os.path.join(self.pc, "history.json"), {"days": [d]})
        runner.save(self.pc, "pc", self.quiet)

        got = read(os.path.join(self.pc, "history.json"))["days"][0]["picks"][0]
        self.assertEqual(got["place"], "びわこ")
        self.assertEqual(got["note"], "大村・宮島 — 波0〜2cm")

        sh(self.other, "git", "pull", "-q", "origin", "main")
        far = read(os.path.join(self.other, "history.json"))["days"][0]["picks"][0]
        self.assertEqual(far["note"], "大村・宮島 — 波0〜2cm")   # 向こうでも化けない

    def test_改行はLFのまま(self):
        write(os.path.join(self.pc, "state/notified_20260920.json"), ["24-9"])
        runner.save(self.pc, "pc", self.quiet)
        with open(os.path.join(self.pc, "state/notified_20260920.json"), "rb") as f:
            self.assertNotIn(b"\r\n", f.read())

    def test_触っていないファイルに差分が出ない(self):
        write(os.path.join(self.pc, "state/notified_20260920.json"), ["24-9"])
        runner.save(self.pc, "pc", self.quiet)
        write(os.path.join(self.pc, "state/notified_20260921.json"), ["17-3"])
        runner.save(self.pc, "pc", self.quiet)
        changed = sh(self.pc, "git", "show", "--stat", "--oneline", "HEAD").splitlines()
        self.assertTrue(any("notified_20260921" in ln for ln in changed))
        self.assertFalse(any("notified_20260920" in ln for ln in changed))


class TestSafety(Base):
    """データ以外の編集を消さないこと"""

    def test_コードを直しかけていたら取り込みを見送る(self):
        # 手元で merge_history.py を直しかけている状態を作る
        path = os.path.join(self.pc, "merge_history.py")
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n# 直しかけ\n")
        # リモートは先に進んでいる
        write(os.path.join(self.other, "history.json"), {"days": [day(date="20260919")]})
        sh(self.other, "git", "add", "-A")
        sh(self.other, "git", "commit", "-q", "-m", "remote")
        sh(self.other, "git", "push", "-q", "origin", "main")

        self.assertFalse(runner.onto_remote(self.pc, self.quiet))
        with open(path, encoding="utf-8") as f:
            self.assertIn("直しかけ", f.read())      # 消えていない

    def test_追跡していないファイルは邪魔しない(self):
        write(os.path.join(self.pc, "logs/yosou_20260920.log"), {"a": 1})
        self.assertEqual(runner.dirty_outside_data(self.pc), [])
        self.assertTrue(runner.onto_remote(self.pc, self.quiet))

    def test_データの変更は邪魔しない(self):
        write(os.path.join(self.pc, "history.json"), {"days": [day()]})
        write(os.path.join(self.pc, "state/notified_20260920.json"), ["24-9"])
        self.assertEqual(runner.dirty_outside_data(self.pc), [])


class TestMain(Base):
    """入口の終了コード"""

    def test_v24のフォルダでなければ3(self):
        self.assertEqual(runner.main(["yosou", "--repo", self.dir]), 3)

    def test_もう動いていたら2(self):
        logs = os.path.join(self.dir, "logs")
        with runner.Lock(os.path.join(logs, "yosou.lock"), log=self.quiet):
            code = runner.main(["yosou", "--repo", self.pc, "--log-dir", logs,
                                "--no-push"])
        self.assertEqual(code, 2)


class TestLock(Base):
    """二重起動の防止（仕様 §8 の2つ目）"""

    def path(self):
        return os.path.join(self.dir, "logs", "yosou.lock")

    def test_2つ目は動かない(self):
        with runner.Lock(self.path(), log=self.quiet) as first:
            self.assertTrue(first)
            with runner.Lock(self.path(), log=self.quiet) as second:
                self.assertFalse(second)

    def test_終わればまた取れる(self):
        with runner.Lock(self.path(), log=self.quiet) as a:
            self.assertTrue(a)
        with runner.Lock(self.path(), log=self.quiet) as b:
            self.assertTrue(b)

    def test_古いロックは無視する(self):
        os.makedirs(os.path.dirname(self.path()), exist_ok=True)
        with open(self.path(), "w") as f:
            f.write("999999 0\n")
        os.utime(self.path(), (0, 0))            # 大昔に作られたことにする
        with runner.Lock(self.path(), stale_minutes=60, log=self.quiet) as got:
            self.assertTrue(got)


class TestGitNeverHangs(Base):
    """画面の無いところで git に人を待たせない（実機で1回目の push が固まった）"""

    def test_人に聞かせない設定を渡している(self):
        seen = {}
        real = subprocess.run

        def spy(args, **kw):
            seen.update(kw.get("env") or {})
            return real(args, **kw)

        subprocess.run = spy
        try:
            runner.git(self.pc, "status", "--porcelain")
        finally:
            subprocess.run = real
        self.assertEqual(seen.get("GIT_TERMINAL_PROMPT"), "0")
        self.assertEqual(seen.get("GCM_INTERACTIVE"), "never")
        self.assertEqual(seen.get("GIT_ASKPASS"), "")

    def test_時間切れでも戻ってくる(self):
        real = subprocess.run

        def slow(args, **kw):
            raise subprocess.TimeoutExpired(args, kw.get("timeout", 1))

        subprocess.run = slow
        try:
            ok, out = runner.git(self.pc, "push", "origin", "HEAD:main")
        finally:
            subprocess.run = real
        self.assertFalse(ok)
        self.assertIn("諦めました", out)

    def test_時間切れはcheckで例外になる(self):
        real = subprocess.run

        def slow(args, **kw):
            raise subprocess.TimeoutExpired(args, 1)

        subprocess.run = slow
        try:
            with self.assertRaises(RuntimeError):
                runner.git(self.pc, "fetch", check=True)
        finally:
            subprocess.run = real


class TestStaleLockWindow(Base):
    """強制終了でロックが残っても、長く居座らせない

    タスク側の打ち切りは yosou が10分。20分前のロックは死んでいるとみなす。
    """

    def test_20分前のロックは捨てる(self):
        logs = os.path.join(self.dir, "logs")
        os.makedirs(logs, exist_ok=True)
        lock = os.path.join(logs, "yosou.lock")
        with open(lock, "w") as f:
            f.write("999999 0\n")
        old = time.time() - 20 * 60
        os.utime(lock, (old, old))
        code = runner.main(["yosou", "--repo", self.pc, "--log-dir", logs,
                            "--no-push", "--python", sys.executable])
        self.assertNotEqual(code, 2)


class TestUnion(unittest.TestCase):
    """通知済みの和集合だけを直接見る"""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_足し合わせる(self):
        a, b = os.path.join(self.dir, "a.json"), os.path.join(self.dir, "b.json")
        write(a, ["24-9", "17-3"])
        write(b, ["17-3", "14-5"])
        self.assertTrue(runner.union_notified(a, b, b))
        self.assertEqual(sorted(read(b)), ["14-5", "17-3", "24-9"])

    def test_形が違えば足さない(self):
        a, b = os.path.join(self.dir, "a.json"), os.path.join(self.dir, "b.json")
        write(a, {"これは": "辞書"})
        write(b, ["24-9"])
        self.assertFalse(runner.union_notified(a, b, b))
        self.assertEqual(read(b), ["24-9"])


class TestTaskArgs(unittest.TestCase):
    """本体の呼び出しが .github/workflows/*.yml と合っているか"""

    class Fake(runner.Task):
        def __init__(self, **kw):
            super().__init__(repo=".", log=lambda *a: None, **kw)
            self.calls = []

        def run_py(self, *args, check=True):
            self.calls.append(list(args))
            return True

        # ★本物の repo（"."）の state/ と logs/ に書かないよう、Kファイルを取るところは止める
        def fetch_kfile(self, **kw):
            return 0

        def recover_kfile(self):
            return None

        def build_kfile24(self, kfile, max_days=5):
            return 0

    def test_yosouはbudget150(self):
        t = self.Fake()
        msg = t.yosou()
        self.assertEqual(t.calls, [["yosou.py", "--budget", "150"]])
        self.assertTrue(msg.startswith("state: "))

    def test_dryなら通知しない(self):
        t = self.Fake(dry=True)
        t.yosou()
        self.assertIn("--dry", t.calls[0])

    def test_prefetch(self):
        t = self.Fake()
        self.assertTrue(t.prefetch().startswith("prefetch: "))
        self.assertEqual(t.calls[0], ["prefetch.py"])
        # 前日の結果も入れる（Kファイルが motor の後に届く日のため）
        self.assertEqual(t.calls[1][0], "settle.py")
        self.assertIn("--kfile", t.calls[1])
        self.assertEqual(t.calls[2][0], "calib.py")      # 予想の精度

    def test_motorはkfileとrawを渡す(self):
        t = self.Fake(v22="/boat/v22")
        t.repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t.repo, True)
        write(os.path.join(t.repo, "motor/latest.json"),
              {"date": "20260920", "values": {str(i): 1 for i in range(600)}})
        msg = t.motor()
        self.assertEqual(t.calls[0][:2], ["motor.py", "--kfile"])
        self.assertIn("--days", t.calls[0])
        self.assertEqual(t.calls[1][0], "settle.py")
        self.assertIn("kfile", t.calls[1][2])
        self.assertIn("raw", t.calls[1][4])
        self.assertTrue(msg.startswith("motor+settle: "))
        # ★h3.py（§39-3）は snap_pack のあとに、v23pc.py と同じ ../v23 の記録で
        names = [c[0] for c in t.calls]
        self.assertLess(names.index("snap_pack.py"), names.index("h3.py"))
        h3 = t.calls[names.index("h3.py")]
        self.assertEqual(h3[1], "--v23")
        self.assertEqual(h3[2], os.path.join(os.path.dirname(os.path.abspath(t.repo)), "v23", "yosou", "days"))
        # ★h1.py（§39-4）は settle のあとに、同じ ../v23 の記録で
        self.assertLess(names.index("settle.py"), names.index("h1.py"))
        self.assertEqual(t.calls[names.index("h1.py")][1:], h3[1:])

    def test_モーター純度が少なければ止める(self):
        t = self.Fake(v22="/boat/v22")
        t.repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t.repo, True)
        write(os.path.join(t.repo, "motor/latest.json"),
              {"date": "20260920", "values": {"1": 1}})
        with self.assertRaises(RuntimeError):
            t.motor()


class TestWorkflows(unittest.TestCase):
    """PC に移した3つが GitHub でも定期で動いていないか

    両方が定期で動く日を作ると、同じレースを二重に通知し、
    自動投票が二重に買いに行く。消したものが戻っていないかを見張る。
    """

    def on_block(self, name):
        """その .yml の on: の塊だけを取り出す（字下げが続く間）"""
        path = os.path.join(V24, ".github", "workflows", name)
        lines = io.open(path, encoding="utf-8").read().splitlines()
        out, inside = [], False
        for line in lines:
            if line.startswith("on:"):
                inside = True
                continue
            if inside:
                if line and not line[0].isspace():
                    break
                if line.lstrip().startswith("#"):
                    continue    # 注釈に書いた "schedule:" を拾わない
                out.append(line)
        self.assertTrue(inside, f"{name} に on: が無い")
        return "\n".join(out)

    def test_PCに移した3つは定期で動かない(self):
        for name in ("motor.yml", "prefetch.yml"):
            block = self.on_block(name)
            self.assertNotIn(
                "schedule:", block,
                f"{name} に schedule: が戻っている。"
                "PC と両方が定期で動くと二重通知・二重投票になる")
            self.assertIn("workflow_dispatch:", block,
                          f"{name} の手動起動が無い（予備運転ができない）")

    def test_yosouの定期は必ず引き継ぎを通る(self):
        # ★2026-11-04 から yosou.yml は10分おきに起きるが、PC が動いていれば
        #   standby.py --check で何もせずに終わる。yosou.py を直に回すと
        #   PC と二重に通知するので、本体は standby.py からしか呼ばない
        path = os.path.join(V24, ".github", "workflows", "yosou.yml")
        text = io.open(path, encoding="utf-8").read()
        self.assertIn("workflow_dispatch:", self.on_block("yosou.yml"))
        self.assertIn("standby.py --check", text)
        self.assertNotIn("python yosou.py", text)
        self.assertNotIn("python runner.py", text)

    def test_見張りと夜の集計は残っている(self):
        for name in ("watchdog.yml", "daily.yml"):
            self.assertIn("schedule:", self.on_block(name),
                          f"{name} の定期実行が消えている")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestStaleLock(unittest.TestCase):
    """強制終了で残った .git/index.lock（2026-11-29〜12-09 に PC で起きた）"""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.tmp, ".git"))
        self.lk = os.path.join(self.tmp, ".git", "index.lock")
        self.lines = []

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_古い印は消す(self):
        import time
        open(self.lk, "w").close()
        t = time.time() - 30 * 60
        os.utime(self.lk, (t, t))
        self.assertTrue(runner.clear_stale_lock(self.tmp, self.lines.append))
        self.assertFalse(os.path.exists(self.lk))
        self.assertTrue(any("消しました" in x for x in self.lines))

    def test_新しい印は残す(self):
        open(self.lk, "w").close()
        self.assertFalse(runner.clear_stale_lock(self.tmp, self.lines.append))
        self.assertTrue(os.path.exists(self.lk))

    def test_印が無ければ何もしない(self):
        self.assertFalse(runner.clear_stale_lock(self.tmp, self.lines.append))
        self.assertEqual(self.lines, [])


class TestFetchKfile(unittest.TestCase):
    """Kファイルを PC で取って v22 に push する（2026-12-09〜。GitHub は 403 で断られる）"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        bare = os.path.join(self.tmp, "origin.git")
        self.v22 = os.path.join(self.tmp, "v22")
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        run = lambda *a, cwd=None: subprocess.run(["git", *a], cwd=cwd, env=env, capture_output=True, check=True)
        run("init", "-q", "--bare", "-b", "main", bare)
        run("clone", "-q", bare, self.v22)
        run("checkout", "-q", "-b", "main", cwd=self.v22)
        os.makedirs(os.path.join(self.v22, "kfile"))
        with open(os.path.join(self.v22, "kfile", "20261117.json.gz"), "w") as f:
            f.write("old")
        with open(os.path.join(self.v22, "kfile.py"), "w") as f:      # 1日ぶん足すだけの見本
            f.write("import os\nopen(os.path.join('kfile','20261208.json.gz'),'w').write('new')\nprint('完了 成功1')\n")
        with open(os.path.join(self.v22, "lhafile.py"), "w") as f:    # pip で入れに行かないように
            f.write("")
        run("-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", cwd=self.v22)
        run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init", cwd=self.v22)
        run("push", "-q", "origin", "main", cwd=self.v22)
        self.bare, self.run = bare, run
        self.lines = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_足して_v22_に_push(self):
        t = runner.Task(self.tmp, python=sys.executable, v22=self.v22, log=self.lines.append)
        self.assertEqual(t.fetch_kfile(), 1)
        out = self.run("log", "-1", "--format=%s %an", cwd=self.bare).stdout.decode()
        self.assertIn("kfile:", out)
        self.assertTrue(any("push しました" in x for x in self.lines))

    def test_増えなければ何もしない(self):
        with open(os.path.join(self.v22, "kfile.py"), "w") as f:
            f.write("print('既存は飛ばす')\n")
        t = runner.Task(self.tmp, python=sys.executable, v22=self.v22, log=self.lines.append)
        self.assertEqual(t.fetch_kfile(), 0)

    def test_結果を_state_に残す(self):
        t = runner.Task(self.tmp, python=sys.executable, v22=self.v22, log=self.lines.append)
        t.fetch_kfile()
        with open(os.path.join(self.tmp, "state", "kfile_pc.json")) as f:
            rep = json.load(f)
        self.assertEqual((rep["added"], rep["first"], rep["push"], rep["lhafile"]), (1, "20261208", "push", "ok"))

    def test_モーター純度が古いと予想の回でも取りに行く(self):
        from datetime import timedelta
        os.makedirs(os.path.join(self.tmp, "motor"), exist_ok=True)
        old = (runner.now_jst() - timedelta(days=20)).strftime("%Y%m%d")
        with open(os.path.join(self.tmp, "motor", "latest.json"), "w") as f:
            json.dump({"date": old, "values": {}}, f)
        t = runner.Task(self.tmp, python=sys.executable, v22=self.v22, log=self.lines.append)
        calls = []
        t.fetch_kfile = lambda **kw: calls.append(kw) or 0
        t.pull_v22 = lambda: ("k", "r")
        t.recover_kfile()
        t.recover_kfile()                     # 30分は2回目に行かない
        self.assertEqual(len(calls), 1)

    def test_403で断られているあいだは6時間あける(self):
        from datetime import timedelta
        os.makedirs(os.path.join(self.tmp, "motor"), exist_ok=True)
        old = (runner.now_jst() - timedelta(days=20)).strftime("%Y%m%d")
        with open(os.path.join(self.tmp, "motor", "latest.json"), "w") as f:
            json.dump({"date": old, "values": {}}, f)
        os.makedirs(os.path.join(self.tmp, "state"), exist_ok=True)
        with open(os.path.join(self.tmp, "state", "kfile_pc.json"), "w") as f:
            json.dump({"added": 0, "kfile_out": ["20261207  HTTP 403"]}, f)
        t = runner.Task(self.tmp, python=sys.executable, v22=self.v22, log=self.lines.append)
        calls = []
        t.fetch_kfile = lambda **kw: calls.append(kw) or 0
        t.pull_v22 = lambda: ("k", "r")
        t.recover_kfile()
        mark = os.path.join(self.tmp, "logs", "kfile_try.json")
        with open(mark) as f:
            self.assertTrue(json.load(f)["refused"])
        with open(mark, "w") as f:                       # 40分前に試したことにする
            json.dump({"t": time.time() - 40 * 60, "refused": True}, f)
        t.recover_kfile()
        self.assertEqual(len(calls), 1)                  # 6時間たつまで行かない

    def test_v22_が無ければ取らない(self):
        t = runner.Task(self.tmp, python=sys.executable, v22=os.path.join(self.tmp, "none"), log=self.lines.append)
        self.assertEqual(t.fetch_kfile(), 0)
        self.assertTrue(any("見当たらない" in x for x in self.lines))
