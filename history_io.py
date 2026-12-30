#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""history_io.py -- history.json（成績の記録）の読み書き

★2026-12-30 08:51、朝の settle.py が書いている最中に3分おきの yosou.py が読み、
  「読めない＝まだ記録が無い」とみなして今日の1日だけで上書きした。50日ぶんの記録が消えた（git の履歴から戻した）。
  yosou と motor / prefetch は別のタスクなので、同じファイルを同時に触ることがある。なので
    書く … 別名で書き終えてから入れ替える（途中の状態は誰にも見えない）
    読む … 読めなければ少し待って読み直し、それでもだめなら git の直近の正常な版を使う。空とはみなさない
"""
import json
import os
import shutil
import subprocess
import time

WAIT = 5.0             # 読めないとき、何秒まで読み直すか
REPLACE_WAIT = 15.0    # Windows では、ほかが開いているあいだ入れ替えられない。何秒まで待つか
BACK = 40              # git をさかのぼる commit の数（そのファイルを変えたものだけ数える）


def _parse(text):
    j = json.loads(text)
    if not isinstance(j, dict):
        raise ValueError("辞書ではない")
    return j


def _git(repo, *args):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, timeout=60)
    if p.returncode != 0:
        raise OSError((p.stderr or b"").decode("utf-8", "replace")[:200])
    return p.stdout.decode("utf-8")


def from_git(path, back=BACK):
    """git に残っている直近の正常な版。(中身, commit) 。無ければ (None, None)"""
    repo, name = os.path.split(os.path.abspath(path))
    try:
        revs = _git(repo, "rev-list", f"-n{back}", "HEAD", "--", name).split()
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None, None
    for r in revs:
        try:
            return _parse(_git(repo, "show", f"{r}:./{name}")), r
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
    return None, None


def read(path, wait=WAIT, log=print):
    """記録を読む。まだ一度も無ければ {}"""
    end = time.time() + wait
    old = None
    while True:
        try:
            with open(path, encoding="utf-8") as f:
                return _parse(f.read())
        except FileNotFoundError:
            if old is None:
                old = from_git(path)
                if old[0] is None:
                    return {}                       # git にも無い＝まだ1件も無い
        except (OSError, ValueError):
            pass
        if time.time() >= end:
            break
        time.sleep(0.2)
    j, rev = old if old and old[0] is not None else from_git(path)
    if os.path.exists(path):                        # 壊れたものも捨てずに残す
        try:
            shutil.copy2(path, path + ".bad")
        except OSError:
            pass
    if j is None:
        log(f"  ★{path} が読めず、git にも正常な版がありません（{path}.bad に残しました）")
        return {}
    log(f"  ★{path} が読めないので、git の {rev[:9]} の版を使います")
    return j


def write(path, obj):
    """別名で書き終えてから入れ替える"""
    tmp = f"{path}.tmp{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(obj, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        end = time.time() + REPLACE_WAIT
        while True:
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if time.time() >= end:
                    raise
                time.sleep(0.1)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def ndays(j):
    return len((j or {}).get("days") or [])
