#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""snap_pack.py -- yosou.py が貯めた判定時オッズを1日1ファイルにまとめる

  snap/YYYYMMDD.jsonl（git に入れない。yosou.py が3分おきに1行ずつ足す）
    → odds_snap/YYYYMMDD.json.gz（git に入れる）
  {"date":"20260926",
   "rows":[{"t":"10:41:07","jcd":24,"rno":5,"left":7,"odds":[120個]}, ...]}

★band_howto.md §15 の続き。本番は締切2〜15分前のオッズで判定し、
  バックテストは確定オッズで判定している。その差（目減り）を、
  買った組だけでなく見たレース全部で測るための記録。
  確定オッズは v22/raw にある。

使い方（runner.py motor が翌朝に呼ぶ）
  python snap_pack.py --date 20260926
  python snap_pack.py                    # 今日より前でまだまとめていない日を全部
"""
import argparse
import glob
import gzip
import json
import os
from datetime import datetime

import official as OF

SRC, OUT = "snap", "odds_snap"


def _read(path):
    """jsonl を読む。(行の並び, 壊れた行の数)。無ければ ([], 0)"""
    rows, bad = [], 0
    if not os.path.exists(path):
        return rows, bad
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                rows.append(json.loads(line))
            except ValueError:
                bad += 1              # 書きかけで落ちた行。捨てる
    return rows, bad


def pack(date):
    """★late.py の記録（{date}_late.jsonl）と判定の入力（{date}_inputs.jsonl、band_howto.md §38）も
    "late" / "inputs" として同じファイルにまとめる。"rows" は前と同じ（bt_snap.py の事前登録の判定が読む）"""
    src, out = f"{SRC}/{date}.jsonl", f"{OUT}/{date}.json.gz"
    lsrc, isrc = f"{SRC}/{date}_late.jsonl", f"{SRC}/{date}_inputs.jsonl"
    if not any(os.path.exists(x) for x in (src, lsrc, isrc)):
        return f"{date}: 記録なし"
    rows, bad = _read(src)
    late, b2 = _read(lsrc)
    inp, b3 = _read(isrc)
    bad += b2 + b3
    old_doc = {}
    if os.path.exists(out):
        # ★既にあれば足し合わせる（同じ日を2回まとめても消えない）
        with gzip.open(out, "rt", encoding="utf-8") as f:
            old_doc = json.load(f)
        old = old_doc.get("rows") or []
        # ★"x" の行（3連単以外の賭式。§30）は3連単の行と同じ時刻でも別もの
        key = lambda r: (r["t"], r["jcd"], r["rno"], "x" in r)
        seen = {key(r) for r in old}
        rows = old + [r for r in rows if key(r) not in seen]
    rows.sort(key=lambda r: (r["jcd"], r["rno"], r["t"]))
    late = (old_doc.get("late") or []) + late
    # 判定の入力はレースごとに最後のものだけ（同じレースを何度も判定する）
    ins = {(r["jcd"], r["rno"]): r for r in (old_doc.get("inputs") or []) + inp if "jcd" in r}
    doc = {"date": date, "rows": rows}
    if late:
        doc["late"] = late
    if ins:
        doc["inputs"] = [ins[k] for k in sorted(ins)]
    os.makedirs(OUT, exist_ok=True)
    with gzip.open(out, "wt", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    for x in (src, lsrc, isrc):
        if os.path.exists(x):
            os.remove(x)
    nr = len({(r["jcd"], r["rno"]) for r in rows})
    return (f"{date}: {len(rows)}回ぶん / {nr}レース" + (f" / 締切直前 {len(late)}回" if late else "")
            + f" → {out}" + (f"（壊れた行 {bad}）" if bad else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None)
    args = ap.parse_args()
    today = datetime.now(OF.JST).strftime("%Y%m%d")
    if args.date:
        dates = [args.date]
    else:
        # ★今日のぶんはまだ yosou が書き足しているので触らない
        dates = sorted({os.path.basename(p)[:8] for p in glob.glob(f"{SRC}/*.jsonl")})
        dates = [d for d in dates if d < today]
    if not dates:
        print("まとめる日はありません")
    for d in dates:
        print(pack(d))


if __name__ == "__main__":
    main()
