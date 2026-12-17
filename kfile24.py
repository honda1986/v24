#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kfile24.py -- Kファイルが無い日の代わりに、モーター純度に要るぶんだけを公式の出走表と直前情報から作る

★2026-11-18 から公式の Kファイル置き場が自動の取得を 403 で断るようになり（GitHub も PC も）、
  モーター純度（motor.py）が 11/17 のまま止まった。節が変わると選手は別のモーターに乗るので、
  古い純度は「別のモーターの数字」になる（v24 は12/9から空欄にしている）。
  motor.py が Kファイルから使うのは、1レースごとの「枠・登録番号・モーター番号・展示タイム」だけ。
  どれも公式の出走表（登録番号・モーター番号・ボート番号）と直前情報（展示タイム）にある。
  v24 は前からこの2つのページを PC で読んでいる。

  kfile24/YYYYMMDD.json.gz  {"date", "src": "official",
                             "races": [{"jcd", "rno", "entries": [{"lane","toban","motor","boat","tenji"}]}]}
  ★結果（着順・払戻）は入れない。結果は settle.py が公式の払戻金一覧から入れる（§37）

  python kfile24.py --kfile ../v22/kfile --days 30 --max-days 5   # Kファイルも kfile24 も無い日を新しい順に5日まで
  python kfile24.py --date 20261216                               # その日だけ作る
  python kfile24.py --check 20261117 --kfile ../v22/kfile         # Kファイルがある日と突き合わせる
"""
import argparse
import gzip
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import beforeinfo as BI
import official as OF
import officialcard as OC

OUT = "kfile24"
THREADS = 4


def race(date, jcd, rno):
    """1レースぶん。出走表か直前情報が取れなければ None"""
    html = OC.fetch(date, jcd, rno, tries=2)
    card = OC.parse(html) if html else None
    if not card or len(card) != 6 or not all(x.get("toban") and x.get("motor") for x in card):
        return None
    info = BI.fetch(date, jcd, rno)
    tenji = (info or {}).get("tenji") or {}
    return {"jcd": jcd, "rno": rno,
            "entries": [{"lane": x["lane"], "toban": x["toban"], "motor": x["motor"],
                         "boat": x.get("boat"), "tenji": tenji.get(x["lane"])} for x in card]}


def open_venues(date):
    """その日に開催している場。1Rの出走表があるかで見る（無い場は「データがありません」の短いページ）"""
    def one(j):
        return j if OC.fetch(date, j, 1, tries=1) else None
    with ThreadPoolExecutor(THREADS) as ex:
        return [j for j in ex.map(one, range(1, 25)) if j]


def build(date, log=print):
    """その日のぶんを作る。作ったレース数"""
    t0 = time.time()
    js = open_venues(date)
    jobs = [(j, r) for j in js for r in range(1, 13)]
    with ThreadPoolExecutor(THREADS) as ex:
        got = list(ex.map(lambda jr: race(date, *jr), jobs))
    races = [r for r in got if r]
    if races:
        os.makedirs(OUT, exist_ok=True)
        with gzip.open(os.path.join(OUT, f"{date}.json.gz"), "wt", encoding="utf-8") as f:
            json.dump({"date": date, "src": "official", "races": races}, f,
                      ensure_ascii=False, separators=(",", ":"))
    log(f"  kfile24 {date}: {len(js)}場 {len(races)}/{len(jobs)}レース  {time.time()-t0:.0f}秒")
    return len(races)


def missing(kfile_dir, days, today=None):
    """直近 days 日のうち、Kファイルも kfile24 も無い日（新しい順）。今日は入れない（展示がまだ）"""
    today = today or datetime.now(OF.JST).date()
    out = []
    for k in range(1, days + 1):
        d = (today - timedelta(days=k)).strftime("%Y%m%d")
        if os.path.exists(os.path.join(kfile_dir or "", f"{d}.json.gz")):
            continue
        if os.path.exists(os.path.join(OUT, f"{d}.json.gz")):
            continue
        out.append(d)
    return out


def check(date, kfile_dir, log=print):
    """Kファイルがある日を作って、登録番号・モーター番号・展示タイムが合うか数える"""
    with gzip.open(os.path.join(kfile_dir, f"{date}.json.gz"), "rt", encoding="utf-8") as f:
        kd = json.load(f)
    ke = {(r["jcd"], r["rno"], e["lane"]): e for r in kd.get("races") or [] for e in r.get("entries") or []}
    keep = OUT
    try:
        globals()["OUT"] = os.path.join(OUT, "_check")
        build(date, log)
        with gzip.open(os.path.join(OUT, f"{date}.json.gz"), "rt", encoding="utf-8") as f:
            od = json.load(f)
    finally:
        globals()["OUT"] = keep
    n = toban = motor = tenji = 0
    for r in od["races"]:
        for e in r["entries"]:
            k = ke.get((r["jcd"], r["rno"], e["lane"]))
            if not k:
                continue
            n += 1
            toban += k.get("toban") == e["toban"]
            motor += k.get("motor") == e["motor"]
            tenji += (k.get("tenji") is not None and e["tenji"] is not None
                      and abs(float(k["tenji"]) - float(e["tenji"])) < 0.005)
    res = {"date": date, "boats": n, "toban": toban, "motor": motor, "tenji": tenji}
    log(f"  突き合わせ {res}")
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kfile", default="../v22/kfile")
    ap.add_argument("--date", default=None)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--max-days", type=int, default=5, help="1回に作る日数の上限（新しい順）")
    ap.add_argument("--check", default=None, help="Kファイルがある日と突き合わせる")
    args = ap.parse_args()
    if args.check:
        res = check(args.check, args.kfile)
        os.makedirs("state", exist_ok=True)
        with open(os.path.join("state", "kfile24_check.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False)
        return 0
    days = [args.date] if args.date else missing(args.kfile, args.days)[:args.max_days]
    if not days:
        print("  kfile24: 作る日はありません")
    for d in days:
        build(d)
    return 0


if __name__ == "__main__":
    sys.exit(main())
