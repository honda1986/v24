#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runner.py -- 定期実行を PC で回すための包み

  python runner.py yosou      予想（3分おきに1回ずつ）
  python runner.py prefetch   当日の出走表を先取り
  python runner.py motor      モーター純度と、前日の結果の取り込み

GitHub Actions では、Python を呼ぶ前後の「取り込み・保存・push」を bash で
書いていた（yosou.yml の save()）。Windows には bash が無いので、それを
Python に移したもの。中身は save() と同じ順番・同じ考え方で、1か所だけ
良くしてある（notified を和集合にする。下の ★2 を見ること）。

1回の実行でやること:

  1. 二重起動を防ぐ（ロック。古いロックは無視する）
  2. リモートを取り込む（予備運転の記録を拾うため）
  3. 本体を動かす
  4. 変更があれば commit して push（失敗しても何も消さない）
  5. ログを残す

★1 git に JSON を混ぜさせない（メモ §26）
   history.json は1行の大きな JSON なので、git から見れば常に同じ行の衝突。
   rebase では直せず、-X theirs で片方を採ると settle の的中・払戻が消える。
   だから毎回リモートを土台に置き直し、自分のぶんを merge_history.py で
   意味を見て足す。rebase も merge も --force も使わない。

★2 notified は和集合にする
   yosou.yml の save() は state/ をローカルで上書きしていた。PC と GitHub の
   両方で動いた日は、片方の「通知済み」が消えて二重通知になる。
   ここでは両方を足し合わせる。どちらかで通知済みなら通知済み。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

import history_io as HIO

JST = timezone(timedelta(hours=9), "JST")

# 取り込みと保存で面倒を見るもの。yosou.yml / motor.yml / prefetch.yml と同じ
DATA_DIRS = ("state", "cache", "motor", "before", "odds_snap", "stats", "oddsx",
             "raw24", "tokuten24", "kfile24", "res24", "form")
DATA_FILES = ("history.json",)

# ★PC と GitHub の引き継ぎ（2026-11-04、pc/README.md §5）
#   どちらも動くたびに state/alive_<host>.json に「最後に動いた時刻」を残す。
#   ・GitHub（standby.py）は PC の心拍が PC_STALE_MIN 分より古いときだけ代わりに回し、
#     PC の心拍が新しくなったら止まる
#   ・PC は GitHub が回している（active で HANDOVER_MIN 分以内）あいだ予想をせず、
#     心拍だけ残して待つ
#   どの瞬間も、予想と通知をするのは片方だけになる。
PC_STALE_MIN = 15
HANDOVER_MIN = 8


def now_jst():
    return datetime.now(JST)


# --------------------------------------------------------------------------
# git
# --------------------------------------------------------------------------
# ★git に「人に聞く」を絶対にさせない（2026-09-20）
#   タスクスケジューラから動くときは画面が無い。GitHub の認証が要る状態で
#   push すると、パスワードを聞く窓を出せずに固まる。実機では1回目の push で
#   止まり、次の周が「まだ動いています」で全部飛ばされた。
#   聞かずに失敗させれば「push できず(次周に持ち越し)」で済む。
GIT_ENV = {
    "GIT_TERMINAL_PROMPT": "0",     # 端末で聞かない
    "GCM_INTERACTIVE": "never",     # Git Credential Manager の窓を出さない
    "GIT_ASKPASS": "",              # 外の入力窓も使わせない
    "SSH_ASKPASS": "",
}
GIT_TIMEOUT = 180                   # 念のための上限。ここまでで必ず戻る
# ★git の作業中の印（.git/index.lock）が強制終了で残ると、fetch だけ通って reset・add・commit が
#   黙って失敗し続ける（2026-11-29 01:23 から 12/9 まで10日間、PC から v24 に何も送れなかった）。
#   タスクは長くても10分で切られるので、これより古い印は git が使っているものではない。消してから進む
STALE_LOCK_MIN = 20


def clear_stale_lock(repo, log=print, minutes=STALE_LOCK_MIN):
    """repo/.git/index.lock が minutes 分より古ければ消す。消したら True"""
    p = os.path.join(repo, ".git", "index.lock")
    try:
        age = (time.time() - os.path.getmtime(p)) / 60
    except OSError:
        return False
    if age < minutes:
        return False
    try:
        os.remove(p)
    except OSError as e:
        log(f"  ★{age:.0f}分前から残っている .git/index.lock を消せません: {e}")
        return False
    log(f"  ★{age:.0f}分前から残っていた .git/index.lock を消しました（強制終了の残り）")
    return True


def git(repo, *args, check=False, timeout=GIT_TIMEOUT):
    """git を1回叩く。(ok, 出力) を返す。止まらない・聞かない"""
    try:
        p = subprocess.run(["git", *args], cwd=repo, capture_output=True,
                           text=True, encoding="utf-8", errors="replace",
                           env=dict(os.environ, **GIT_ENV), timeout=timeout)
    except subprocess.TimeoutExpired:
        out = f"git {' '.join(args)}: {timeout}秒で戻ってこないので諦めました"
        if check:
            raise RuntimeError(out)
        return False, out
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {p.stderr.strip()}")
    return p.returncode == 0, (p.stdout or "") + (p.stderr or "")


def branch(repo):
    ok, out = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    name = out.strip()
    return name if ok and name and name != "HEAD" else "main"


def ensure_identity(repo):
    """コミットする人の名前。無ければ入れておく（PC では初回だけ）"""
    for key, val in (("user.name", "boat-pc"), ("user.email", "boat-pc@local")):
        ok, out = git(repo, "config", "--get", key)
        if not ok or not out.strip():
            git(repo, "config", key, val)


# --------------------------------------------------------------------------
# 取り込み（リモートを土台にして、自分の書いたぶんを載せ直す）
# --------------------------------------------------------------------------
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, obj):
    """UTF-8 / 改行は LF で書く（Windows で CRLF になると全行差分になる）"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False)


def union_notified(mine_path, theirs_path, out_path):
    """通知済みの一覧を足し合わせる。どちらかで通知済みなら通知済み"""
    mine = load_json(mine_path, []) or []
    theirs = load_json(theirs_path, []) or []
    if not isinstance(mine, list) or not isinstance(theirs, list):
        return False
    merged = list(dict.fromkeys([*theirs, *mine]))   # 並びは残す。重複だけ落とす
    save_json(out_path, merged)
    return True


def snapshot(repo, tmp):
    """いま手元にある書き込みを退避する（reset --hard で消える前に）"""
    for d in DATA_DIRS:
        src = os.path.join(repo, d)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(tmp, d), dirs_exist_ok=True)
    for f in DATA_FILES:
        src = os.path.join(repo, f)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(tmp, f))


def integrate(tmp, repo, log=print):
    """退避した自分のぶんを、リモートの上に意味を見て載せる

    - state/notified_*.json … 和集合（★2）
    - state/ のそれ以外, cache/, motor/ … ローカル優先
    - history.json … merge_history.py（★1）
    """
    for d in DATA_DIRS:
        src = os.path.join(tmp, d)
        if not os.path.isdir(src):
            continue
        dst = os.path.join(repo, d)
        os.makedirs(dst, exist_ok=True)
        for name in sorted(os.listdir(src)):
            s, t = os.path.join(src, name), os.path.join(dst, name)
            if os.path.isdir(s):
                shutil.copytree(s, t, dirs_exist_ok=True)
                continue
            if d == "state" and name.startswith("notified_") and os.path.isfile(t):
                if union_notified(s, t, t):
                    continue          # 足し合わせた。上書きはしない
            # ★心拍は新しいほうを残す。手元の「相手の心拍」は取り込んだ時点の
            #   古い写しなので、ローカル優先で上書きすると相手の最新を消してしまう
            if d == "state" and name.startswith("alive_") and os.path.isfile(t):
                if (load_json(t, {}) or {}).get("t", "") >= (load_json(s, {}) or {}).get("t", ""):
                    continue
            shutil.copy2(s, t)

    mine = os.path.join(tmp, "history.json")
    out = os.path.join(repo, "history.json")
    if os.path.isfile(mine):
        p = subprocess.run([sys.executable, "merge_history.py", mine, out],
                           cwd=repo, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if p.returncode != 0:
            log(f"  history.json を統合できず、自分のぶんを使います: "
                f"{(p.stderr or '').strip()[:120]}")
            shutil.copy2(mine, out)
        elif p.stdout:
            log("  " + p.stdout.strip())


def dirty_outside_data(repo):
    """データ以外に手を加えたファイル（reset --hard で消えてしまうもの）

    ★GitHub は毎回まっさらな checkout なので起きなかったが、PC では
      コードを直しかけたまま定期実行が回ることがある。消してはいけない。
    """
    ok, out = git(repo, "status", "--porcelain")
    if not ok:
        return []
    names = []
    for line in out.splitlines():
        if not line or line.startswith("??"):      # 追跡していないものは消えない
            continue
        path = line[3:].strip().strip('"').split(" -> ")[-1]
        if path.split("/")[0] in DATA_DIRS or path in DATA_FILES:
            continue
        names.append(path)
    return names


def onto_remote(repo, log=print):
    """リモートを土台に置き直して、自分の書いたぶんを載せ直す

    fetch できなければ何もしない（ネットが無いときに手元を壊さないため）。
    データ以外に手を加えたファイルがあるときも、置き直さない（消さないため）。
    """
    clear_stale_lock(repo, log)
    dirty = dirty_outside_data(repo)
    if dirty:
        log("  ★データ以外に手を加えたファイルがあります: "
            + ", ".join(dirty[:5]) + ("…" if len(dirty) > 5 else ""))
        log("    消さないために、リモートの取り込みを見送ります"
            "（commit するか元に戻すと、また取り込みます）")
        return False
    br = branch(repo)
    ok, out = git(repo, "fetch", "-q", "origin", br)
    if not ok:
        log(f"  リモートを取れず（{out.strip()[:120]}）。手元のまま進みます")
        return False
    tmp = tempfile.mkdtemp(prefix="runner-")
    try:
        snapshot(repo, tmp)
        git(repo, "rebase", "--quit")          # 途中の rebase を解除
        git(repo, "checkout", "-q", "-B", br)
        ok, out = git(repo, "reset", "-q", "--hard", f"origin/{br}")
        if not ok:          # ★黙って進むと、古い手元のまま回り続ける
            log(f"  ★リモートに置き直せず: {out.strip()[:200]}")
        integrate(tmp, repo, log)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return True


def guard_history(repo, log=print):
    """壊れた・日数が減った history.json を commit しない（2026-12-30）。直前の版に無くした日を足し戻す。
    ふだんは何もしない。onto_remote のすぐ後に呼ぶので、直前の版 = リモートの版"""
    for name in DATA_FILES:
        path = os.path.join(repo, name)
        now = load_json(path, None)
        old, rev = HIO.from_git(path)
        if old is None or (isinstance(now, dict) and HIO.ndays(now) >= HIO.ndays(old)):
            continue
        log(f"  ★{name} の日数が減っています（{HIO.ndays(old)}日 → "
            f"{HIO.ndays(now) if isinstance(now, dict) else '読めない'}）。{rev[:9]} の版に足し戻します")
        with tempfile.TemporaryDirectory(prefix="runner-") as tmp:
            mine = os.path.join(tmp, name)
            save_json(mine, now if isinstance(now, dict) else {})
            HIO.write(path, old)
            p = subprocess.run([sys.executable, "merge_history.py", mine, path], cwd=repo, capture_output=True,
                               text=True, encoding="utf-8", errors="replace")
            if p.returncode != 0:
                log(f"  ★足し戻せず、直前の版のままにします: {(p.stderr or '').strip()[:120]}")
                HIO.write(path, old)


def save(repo, message, log=print, push=True):
    """リモートを取り込んでから、変更を commit して push する

    ★push に失敗しても何も消さない。次の周がまた push する。
    """
    ensure_identity(repo)
    onto_remote(repo, log)
    br = branch(repo)
    guard_history(repo, log)
    for p in (*DATA_DIRS, *DATA_FILES):
        if os.path.exists(os.path.join(repo, p)):
            git(repo, "add", "-A", p)
    ok, _ = git(repo, "diff", "--cached", "--quiet")
    if ok:
        log("  変更なし")
        return "変更なし"
    ok, out = git(repo, "commit", "-q", "-m", message)
    if not ok:
        log(f"  ★commit できず: {out.strip()[:200]}")
        return "commit できず"
    if not push:
        log("  commit だけしました（push しない指定）")
        return "commit"
    ok, out = git(repo, "push", "-q", "origin", f"HEAD:{br}")
    if not ok:
        log(f"  push できず(次周に持ち越し): {out.strip()[:200]}")
        low = out.lower()
        if ("authentication" in low or "could not read" in low
                or "terminal prompts disabled" in low or "403" in low):
            log("  ★GitHub のログインがまだです。画面のある窓で1回 push して"
                "ください:  cd C:\\boat\\v24 && git push origin HEAD:main")
        return "push できず"
    log("  push しました")
    return "push"


# --------------------------------------------------------------------------
# 心拍（PC と GitHub の引き継ぎ）
# --------------------------------------------------------------------------
def alive_path(repo, host):
    return os.path.join(repo, "state", f"alive_{host}.json")


def read_alive(repo, host):
    return load_json(alive_path(repo, host), {}) or {}


def touch_alive(repo, host, **extra):
    """state/alive_<host>.json に「いま動いた」を残す（extra は motor=日付 など）"""
    a = read_alive(repo, host)
    a.update(extra)
    a["t"] = now_jst().isoformat(timespec="seconds")
    save_json(alive_path(repo, host), a)
    return a


def alive_minutes(a, now=None):
    """心拍が何分前か。無ければ None"""
    try:
        t = datetime.fromisoformat(a["t"])
    except (KeyError, TypeError, ValueError):
        return None
    return ((now or now_jst()) - t).total_seconds() / 60


def gh_running(repo, now=None):
    """GitHub の予備運転がいま回っているか（PC はそのあいだ予想しない）"""
    a = read_alive(repo, "gh")
    m = alive_minutes(a, now)
    return bool(a.get("active")) and m is not None and m < HANDOVER_MIN, m


# --------------------------------------------------------------------------
# 二重起動の防止
# --------------------------------------------------------------------------
class Lock:
    """同じタスクが二重に動かないようにする。古いロックは無視する"""

    def __init__(self, path, stale_minutes=60, log=print):
        self.path = path
        self.stale = stale_minutes * 60
        self.log = log
        self.taken = False

    def __enter__(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(f"{os.getpid()} {int(time.time())}\n")
                self.taken = True
                return True
            except FileExistsError:
                age = time.time() - os.path.getmtime(self.path)
                if age < self.stale:
                    self.log(f"  もう動いています（{self.path} が {age/60:.0f}分前から）。"
                             "この回は何もしません")
                    return False
                self.log(f"  古いロックを捨てます（{age/60:.0f}分前）")
                try:
                    os.unlink(self.path)
                except OSError:
                    return False
        return False

    def __exit__(self, *exc):
        if self.taken:
            try:
                os.unlink(self.path)
            except OSError:
                pass
        return False


# --------------------------------------------------------------------------
# タスク
# --------------------------------------------------------------------------
class Task:
    """本体を動かすところ。引数は .github/workflows/*.yml と同じにしてある"""

    def __init__(self, repo, python=None, v22=None, dry=False,
                 timeout=600, log=print):
        self.repo = repo
        self.python = python or sys.executable
        self.v22 = v22
        self.dry = dry
        self.timeout = timeout
        self.log = log

    def run_py(self, *args, check=True):
        cmd = [self.python, *args]
        self.log("  $ " + " ".join(args))
        try:
            p = subprocess.run(cmd, cwd=self.repo, timeout=self.timeout,
                               capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            self.log(f"  ★{self.timeout}秒で切りました")
            if check:
                raise
            return False
        for line in (p.stdout or "").splitlines():
            self.log("  | " + line)
        if p.returncode != 0:
            self.log(f"  ★失敗 (code {p.returncode}) "
                     + (p.stderr or "").strip()[:300])
            if check:
                raise RuntimeError(f"{args[0]} が失敗しました")
            return False
        return True

    # yosou.yml: python yosou.py --budget 150
    def motor_age(self):
        """motor/latest.json の日付が何日前か。読めなければ None"""
        j = load_json(os.path.join(self.repo, "motor", "latest.json"), {}) or {}
        try:
            d = datetime.strptime(str(j.get("date")), "%Y%m%d").date()
        except ValueError:
            return None
        return (now_jst().date() - d).days

    def recover_kfile(self):
        """★モーター純度が古い（yosou.py は3日より古いと予想を止める）あいだは、予想の回でも
        30分に1回 Kファイルを取りに行き、足せたらモーター純度を作り直す（2026-12-09）。
        朝の motor・prefetch だけだと、取れなかった日は次の回（最大6時間後）まで予想が止まるため"""
        if self.dry:                        # 試し運転では取りに行かない（state にも書かない）
            return
        age = self.motor_age()
        if age is not None and age <= 2:
            return
        mark = os.path.join(self.repo, "logs", "kfile_try.json")
        prev = load_json(mark, {}) or {}
        # ★置き場が 403 で断っているあいだは6時間に1回にする（断られている所を30分おきに叩かない）
        wait = 6 * 3600 if prev.get("refused") else 30 * 60
        if time.time() - prev.get("t", 0) < wait:
            return
        save_json(mark, {"t": time.time()})
        self.log(f"--- モーター純度が {age}日前なので、Kファイルを取りに行きます ---")
        kfile, _ = self.pull_v22()
        added = self.fetch_kfile(timeout=360)       # kfile24 は motor・prefetch で作る（ここは10分で切られる）
        rep = load_json(os.path.join(self.repo, "state", "kfile_pc.json"), {}) or {}
        refused = not added and any("HTTP 403" in x for x in rep.get("kfile_out") or [])
        save_json(mark, {"t": time.time(), "refused": refused})
        if added:
            self.run_py("motor.py", "--kfile", kfile, "--days", "400", "--kfile2", "kfile24",
                        "--out", "motor/latest.json", check=False)

    def yosou(self):
        self.recover_kfile()
        args = ["yosou.py", "--budget", "150"]
        if self.dry:
            args.append("--dry")
        self.run_py(*args, check=False)     # 失敗しても次の周が拾う
        return f"state: {now_jst():%H%M}"

    def pull_v22(self):
        if self.v22 and os.path.isdir(os.path.join(self.v22, ".git")):
            clear_stale_lock(self.v22, self.log)
            # ★PC が Kファイルを足して commit していることがある（fetch_kfile）ので rebase で取り込む
            ok, out = git(self.v22, "pull", "-q", "--rebase", "--autostash")
            self.log("  v22 を取り込みました" if ok
                     else f"  v22 を取り込めず: {out.strip()[:120]}")
        return (os.path.join(self.v22 or "../v22", "kfile"),
                os.path.join(self.v22 or "../v22", "raw"))

    def fetch_kfile(self, days=30, timeout=900):
        """Kファイル（競走成績）を PC で取って v22 に push する（2026-12-09〜）。足した日数を返す

        ★公式の Kファイル置き場（www1.mbrace.or.jp）が GitHub Actions を 403 で断るようになり、
          v22 の kfile daily は 11/18 を最後に1件も足せていない（ジョブは「成功」と出る）。
          v24 はモーター純度・結果を Kファイルから作るので「モーター純度が古すぎます」で予想を止めていた。
          PC からは届くので、v22 の kfile.py をそのまま PC で回す。既にある日は飛ばす（直近 days 日）。
          v22 に push すれば、GitHub の予備運転も v23 も今までどおり v22 の Kファイルを読める。
        """
        v22 = self.v22
        rep = {"t": now_jst().isoformat(timespec="seconds")}
        out_path = os.path.join(self.repo, "state", "kfile_pc.json")

        def report(**kv):
            """PC のログは GitHub に上がらないので、結果を state に残す（次の push で上がる）。
            ★公開されるので、kfile.py の出力は日付・件数・HTTP の番号の行だけ"""
            rep.update(kv)
            save_json(out_path, rep)
        if not v22 or not os.path.isfile(os.path.join(v22, "kfile.py")):
            self.log("  ★v22 の kfile.py が見当たらないので、Kファイルを取れません")
            report(result="kfile.py が無い", v22=bool(v22 and os.path.isdir(v22)))
            return 0
        clear_stale_lock(v22, self.log)

        def run(args, timeout):
            try:
                p = subprocess.run([self.python, *args], cwd=v22, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=timeout)
            except subprocess.TimeoutExpired:
                self.log(f"  ★{args[0]} は{timeout}秒で切りました")
                return False, ""
            return p.returncode == 0, (p.stdout or "") + (p.stderr or "")
        # LZH の展開に lhafile が要る（Windows 用の wheel がある）。無ければ1回だけ入れる
        if run(["-c", "import lhafile"], 60)[0]:
            rep["lhafile"] = "ok"
        else:
            ok, out = run(["-m", "pip", "install", "-q", "lhafile"], 300)
            self.log("  lhafile を入れました" if ok else f"  ★lhafile を入れられず: {out.strip()[-200:]}")
            rep["lhafile"] = "入れた" if ok else "入れられず"
        before = set(os.listdir(os.path.join(v22, "kfile"))) if os.path.isdir(os.path.join(v22, "kfile")) else set()
        ok, out = run(["kfile.py", "--days", str(days), "--workers", "3", "--gap", "1.0"], timeout)
        for line in out.splitlines()[-6:]:
            self.log("  | " + line)
        rep["kfile_ok"] = ok
        rep["kfile_out"] = [x.strip()[:80] for x in out.splitlines()
                            if re.match(r"\s*(対象|完了|失敗|\d{8}\s+HTTP|\d{8}\s+\S+Error)", x)][-12:]
        after = set(os.listdir(os.path.join(v22, "kfile"))) if os.path.isdir(os.path.join(v22, "kfile")) else set()
        added = sorted(after - before)
        report(added=len(added), first=added[0][:8] if added else None, last=added[-1][:8] if added else None)
        if not added:
            return 0
        self.log(f"  Kファイルを {len(added)}日ぶん足しました（{added[0][:8]}〜{added[-1][:8]}）")
        if self.dry:
            return len(added)
        ensure_identity(v22)
        git(v22, "add", "kfile")
        ok, out = git(v22, "commit", "-q", "-m", f"kfile: {now_jst():%Y-%m-%d} (PC)")
        if not ok:
            self.log(f"  ★v22 に commit できず: {out.strip()[:200]}")
            report(push="commit できず")
            return len(added)
        for _ in range(3):
            if git(v22, "pull", "-q", "--rebase", "--autostash")[0]:
                ok, out = git(v22, "push", "-q", "origin", "HEAD:main")
                if ok:
                    self.log("  v22 に Kファイルを push しました")
                    report(push="push")
                    return len(added)
                self.log(f"  ★v22 に push できず（手元では使えます）: {out.strip()[:200]}")
                report(push="403" if "403" in out else ("denied" if "denied" in out.lower() else "push できず"))
            else:
                git(v22, "rebase", "--abort")
            time.sleep(5)
        return len(added)

    def build_kfile24(self, kfile, max_days=5):
        """Kファイルが無い日のモーター純度の材料を、公式の出走表と直前情報から作る（kfile24.py）。
        新しい順に max_days 日まで。作った日数を返す。★1回目だけ、Kファイルのある日（11/17）と突き合わせる"""
        if self.dry:
            return 0
        if not os.path.exists(os.path.join(self.repo, "state", "kfile24_check.json")) \
                and os.path.exists(os.path.join(kfile, "20261117.json.gz")):
            self.run_py("kfile24.py", "--check", "20261117", "--kfile", kfile, check=False)
        before = set(os.listdir(os.path.join(self.repo, "kfile24"))) \
            if os.path.isdir(os.path.join(self.repo, "kfile24")) else set()
        self.run_py("kfile24.py", "--kfile", kfile, "--days", "30", "--max-days", str(max_days), check=False)
        after = set(os.listdir(os.path.join(self.repo, "kfile24"))) \
            if os.path.isdir(os.path.join(self.repo, "kfile24")) else set()
        return len(after - before)

    def build_form(self, kfile, raw, max_days=4):
        """v23 の §44 の補正の材料（band_howto.md §44-3）。失敗しても止めない。
        Kファイルが無い日（11/18〜）の登録番号・組・確定オッズを公式から（res24.py、新しい順に max_days 日まで）、
        それと Kファイル＋raw から選手ごとの節の成績（form.py → form/latest.json。v23pc.py が v23 に写す）"""
        if self.dry:
            return
        self.run_py("res24.py", "--max-days", str(max_days), check=False)
        self.run_py("form.py", "--kfile", kfile, "--raw", raw, check=False)

    # prefetch.yml: python prefetch.py || true
    def prefetch(self):
        self.run_py("prefetch.py", check=False)
        # ★前日の結果をここでも入れる（2026-10-03）。v22 の Kファイルは
        #   03:00 の予定が GitHub の遅れで毎日 05:40〜07:50 にずれ込み、
        #   06:00 の motor より後に届く日が多い。そのままだと結果が
        #   丸1日遅れて（D+2 の朝に）入っていた。settle は未確定の組だけを
        #   埋めるので、何度回しても同じ結果になる。
        kfile, raw = self.pull_v22()
        # ★Kファイルは PC で取る（fetch_kfile）。朝の motor より後に足せた日は、ここでモーター純度も作り直す
        if self.fetch_kfile() + self.build_kfile24(kfile):
            self.run_py("motor.py", "--kfile", kfile, "--days", "400", "--kfile2", "kfile24",
                        "--out", "motor/latest.json", check=False)
        self.run_py("settle.py", "--kfile", kfile, "--raw", raw, check=False)
        self.run_py("calib.py", "--kfile", kfile, check=False)     # 予想の精度
        self.build_form(kfile, raw)                                 # ★前節・今節の成績（§44-3）
        return f"prefetch: {now_jst():%Y%m%d-%H%M}"

    # motor.yml: v22 を取り込む → motor.py → settle.py
    def motor(self):
        kfile, raw = self.pull_v22()
        self.fetch_kfile()                  # ★Kファイルは PC で取る（GitHub は 403 で断られる）
        # ★settle は motor と関係が無いので、motor が転んでも必ず走らせる。
        #   前は motor.py の失敗や「500人未満」で例外を投げ、settle まで
        #   届かなかった。結果（的中・払戻）が入らない原因になる。
        bad = None
        self.build_kfile24(kfile)
        try:
            self.run_py("motor.py", "--kfile", kfile, "--days", "400",
                        "--kfile2", "kfile24", "--out", "motor/latest.json")
            # motor.yml と同じ検算。500人に満たなければ止める
            j = load_json(os.path.join(self.repo, "motor/latest.json"), {})
            n = len(j.get("values") or {})
            self.log(f"  モーター純度 {j.get('date')} {n}人")
            if n < 500:
                raise RuntimeError(f"モーター純度が {n}人 しかありません（500人未満）")
        except Exception as e:
            bad = e
            self.log(f"  ★motor は失敗しましたが settle は続けます: {e}")
        self.run_py("settle.py", "--kfile", kfile, "--raw", raw, check=False)
        # ★予想の精度（stats/calib.json）。内訳は14日で消えるので毎朝集計して残す
        self.run_py("calib.py", "--kfile", kfile, check=False)
        self.build_form(kfile, raw)                                 # ★前節・今節の成績（§44-3）
        # ★検証用の記録（2026-09-25）。どちらも失敗しても本体は止めない。
        #   ・判定時オッズ（yosou が snap/ に貯めた分）を1日1ファイルに
        #   ・前日〜3日前の直前情報（展示進入・展示ST・風向）を before/ に。
        #     既にある日は collect_before.py がすぐ戻るので、PC が止まっていた
        #     日も次の朝に取り戻せる
        self.run_py("snap_pack.py", check=False)
        # ★v23 の勝負を v24 の見立てで間引いたらの記録（h3.py、band_howto.md §39-3。測るだけ）。
        #   snap_pack のあと（前日の判定の入力とオッズが odds_snap/ にそろってから）。v23 の clone は v23pc.py と同じ ../v23
        v23_days = os.path.join(os.path.dirname(os.path.abspath(self.repo)), "v23", "yosou", "days")
        self.run_py("h3.py", "--v23", v23_days, check=False)
        # ★v24 の帯を v23 の見立てで絞ったらの記録（h1.py、§39-4。測るだけ）。settle のあと（結果が入ってから）
        self.run_py("h1.py", "--v23", v23_days, check=False)
        today = now_jst().date()
        for k in (3, 2, 1):
            d = (today - timedelta(days=k)).strftime("%Y%m%d")
            self.run_py("collect_before.py", "--date", d, check=False)
        # ★3連単以外の賭式の確定オッズ（band_howto.md §30）。既にある日はすぐ戻る。
        #   1日で約700リクエストかかるので、さかのぼるのは2日まで
        for k in (2, 1):
            d = (today - timedelta(days=k)).strftime("%Y%m%d")
            self.run_py("collect_odds.py", "--date", d, check=False)
        # ★v22 の raw / tokuten が空の日の代わり（band_howto.md §31）。v22 にあれば作らない
        for k in (2, 1):
            d = (today - timedelta(days=k)).strftime("%Y%m%d")
            self.run_py("collect_raw.py", "--date", d, "--kfile", kfile, "--raw", raw,
                        "--tokuten", os.path.join(os.path.dirname(kfile), "tokuten"), check=False)
        if bad:
            raise bad
        return f"motor+settle: {now_jst():%Y%m%d}"


TASKS = {"yosou": 600, "prefetch": 1500, "motor": 3000,    # 打ち切りの秒数
         "late": 17 * 3600}       # ★締切直前の判定を影でやる（late.py、band_howto.md §38）。朝から夜まで回り続ける


# --------------------------------------------------------------------------
class Log:
    """1行ずつ画面とファイルに書く"""

    def __init__(self, path):
        self.path = path

    def __call__(self, text):
        line = f"{now_jst():%H:%M:%S} {text}"
        print(line, flush=True)
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write(line + "\n")
        except OSError:
            pass


def main(argv=None):
    ap = argparse.ArgumentParser(description="定期実行を PC で回す")
    ap.add_argument("task", choices=sorted(TASKS))
    ap.add_argument("--repo", default=".", help="v24 のフォルダ（既定は今いる場所）")
    ap.add_argument("--v22", default="../v22", help="v22 のフォルダ（motor で使う）")
    ap.add_argument("--log-dir", default="logs")
    ap.add_argument("--python", default=None, help="本体を動かす python")
    ap.add_argument("--timeout", type=int, default=None, help="打ち切りの秒数")
    ap.add_argument("--dry", action="store_true", help="yosou を通知せずに動かす")
    ap.add_argument("--no-push", dest="push", action="store_false", default=True)
    ap.add_argument("--host", default="pc", help="心拍の名前（PC は pc のまま）")
    args = ap.parse_args(argv)

    t_start = time.time()                 # v23 を回すときの持ち時間の起点（タスクは10分で切られる）
    repo = os.path.abspath(args.repo)
    if not os.path.isdir(os.path.join(repo, ".git")):
        print(f"v24 のフォルダではありません: {repo}")
        return 3

    log_dir = args.log_dir if os.path.isabs(args.log_dir) \
        else os.path.join(repo, args.log_dir)
    log = Log(os.path.join(log_dir, f"{args.task}_{now_jst():%Y%m%d}.log"))
    timeout = args.timeout or TASKS[args.task]

    # ★古すぎる値にしないこと。強制終了されるとロックのファイルが残るので、
    #   長すぎるとその間ずっと「まだ動いています」で何もしなくなる。
    #   タスク側の打ち切り（yosou は10分）より少しだけ長ければよい。
    with Lock(os.path.join(log_dir, f"{args.task}.lock"),
              stale_minutes=max(15, timeout // 60 + 5), log=log) as got:
        if not got:
            return 2
        log(f"=== {args.task} 開始 ===")
        task = Task(repo, python=args.python, v22=os.path.abspath(args.v22),
                    dry=args.dry, timeout=timeout, log=log)
        # ★late は git に触らない（記録は snap/ に書き、翌朝 motor の snap_pack が上げる）。
        #   一日中回るので、ここで取り込み・push をすると3分おきの yosou とぶつかる
        if args.task == "late":
            task.run_py("late.py", check=False)
            log(f"=== {args.task} 終わり ===")
            return 0
        onto_remote(repo, log)              # 予備運転のぶんを取り込む
        touch_alive(repo, args.host)
        # ★GitHub が予備運転しているあいだは予想しない（二重通知・二重投票を防ぐ）。
        #   心拍だけ push すれば GitHub が気づいて止まり、次の周から PC が回す
        running, m = gh_running(repo)
        if args.task == "yosou" and args.host == "pc" and running:
            log(f"  GitHub が予備運転中です（{m:.0f}分前）。止まるのを待つので、"
                "この回は予想しません")
            save(repo, f"alive: {now_jst():%H%M}", log, push=args.push)
            return 0
        try:
            message = getattr(task, args.task)()
        except Exception as e:
            log(f"★{type(e).__name__}: {e}")
            save(repo, f"{args.task}(途中まで): {now_jst():%H%M}", log, push=args.push)
            return 1
        if args.task in ("motor", "prefetch"):    # 予備運転が「今日はもう済んだ」と分かるように
            touch_alive(repo, args.host, **{args.task: now_jst().strftime("%Y%m%d")})
        save(repo, message, log, push=args.push)
        # ★v23 も PC で回す（2026-11-19〜。公式が GitHub からの接続を断るため。v23pc.py）。
        #   v24 のあとに、残りの時間で15分ごとに1周。転んでも v24 には響かせない
        if args.task == "yosou" and args.host == "pc" and not args.dry:
            try:
                import v23pc
                v23pc.maybe_run(repo, os.path.abspath(args.v22), task.python, log, log_dir,
                                t_start, git, push=args.push)
            except Exception as e:
                log(f"  ★v23 は失敗: {type(e).__name__}: {e}")
        log(f"=== {args.task} 終わり ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
