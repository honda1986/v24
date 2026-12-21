#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""res24.py -- Kファイルが止まった日（2026-11-18〜）の「前節・今節の成績」の材料を公式から作る（band_howto.md §44-3）

★form.py が選手ごとに「3着内 − 市場の3着内確率」（相手と枠を加味した成績）を数えるのに、1レースごとの
    ・6艇の登録番号  ・3連単の組（3着内に入った艇）  ・確定3連単オッズ（市場の3着内確率）
  が要る。11/17 までは Kファイル＋raw にある。11/18 から Kファイルが 403 で取れないので（kfile24.py と同じ事情）、
  公式から作る。新しいパーサは作らず、v24 が前から使っているものだけを使う:
    登録番号        … kfile24/（公式の出走表）。その日が無ければ出走表を読む（officialcard）
    組              … 公式の払戻金一覧（settle.parse_pay、§37 から動いている）
    確定3連単オッズ … 公式の odds3t（official.fetch_odds。締切のあとは確定の値）
  ★Kファイルと違って、F・欠場は分からない（3着内でなければ0として数える）。どちらも少ない

  res24/YYYYMMDD.json.gz  {"date", "src": "official",
                           "races": [{"jcd", "rno", "toban": [6], "hit": "a-b-c", "odds": [120] or null}]}

  python res24.py --max-days 4        # まだ無い日を新しい順に4日まで（FROM〜昨日）
  python res24.py --date 20261220     # その日だけ作る（あっても作り直す）
"""
import argparse
import gzip
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import official as OF

OUT = "res24"
KF24 = "kfile24"
FROM = "20261118"          # Kファイルが無くなった日
THREADS = 4


def missing(today=None, out=OUT, frm=FROM):
    """FROM〜昨日のうち、まだ作っていない日（新しい順）。今日は入れない（結果がそろっていない）"""
    today = today or datetime.now(OF.JST).date()
    d = today - timedelta(days=1)
    stop = datetime.strptime(frm, "%Y%m%d").date()
    res = []
    while d >= stop:
        s = d.strftime("%Y%m%d")
        if not os.path.exists(os.path.join(out, f"{s}.json.gz")):
            res.append(s)
        d -= timedelta(days=1)
    return res


def toban_map(date, kf24=KF24):
    """kfile24 の (jcd, rno) -> [6艇の登録番号]。無ければ {}"""
    p = os.path.join(kf24, f"{date}.json.gz")
    if not os.path.exists(p):
        return {}
    with gzip.open(p, "rt", encoding="utf-8") as f:
        kd = json.load(f)
    out = {}
    for r in kd.get("races") or []:
        tb = {int(e["lane"]): e.get("toban") for e in r.get("entries") or []}
        if all(tb.get(b) for b in range(1, 7)):
            out[(int(r["jcd"]), int(r["rno"]))] = [int(tb[b]) for b in range(1, 7)]
    return out


def card_toban(date, jcd, rno):
    """公式の出走表から6艇の登録番号。取れなければ None"""
    import officialcard as OC
    html = OC.fetch(date, jcd, rno, tries=2)
    card = OC.parse(html) if html else None
    if not card or len(card) != 6 or not all(x.get("toban") for x in card):
        return None
    tb = {int(x["lane"]): int(x["toban"]) for x in card}
    return [tb.get(b) for b in range(1, 7)] if all(tb.get(b) for b in range(1, 7)) else None


def assemble(pay, tbm, odds):
    """払戻金一覧の {(jcd,rno): (組, 払戻)}・登録番号・オッズ → races。登録番号の無いレースは捨てる"""
    races = []
    for (j, r) in sorted(pay):
        tb = tbm.get((j, r))
        if not tb:
            continue
        o = odds.get((j, r))
        races.append({"jcd": j, "rno": r, "toban": tb, "hit": pay[(j, r)][0],
                      "odds": [float(x) for x in o] if o and len(o) == 120 else None})
    return races


def build(date, out=OUT, log=print, pay_fn=None, odds_fn=None, card_fn=None, kf24=KF24):
    """その日のぶんを作る。作ったレース数（払戻金一覧が取れなければ None＝まだ。次の回に持ち越す）"""
    import settle as ST
    pay_fn = pay_fn or ST.official_kmap
    odds_fn = odds_fn or (lambda d, j, r: OF.fetch_odds(d, j, r, tries=2, verbose=False))
    card_fn = card_fn or card_toban
    t0 = time.time()
    pay = pay_fn(date)
    if not pay:
        log(f"  res24 {date}: 払戻金一覧が取れません（次の回に）")
        return None
    tbm = toban_map(date, kf24)
    need = [jr for jr in pay if jr not in tbm]
    if need:
        with ThreadPoolExecutor(THREADS) as ex:
            for jr, tb in zip(need, ex.map(lambda jr: card_fn(date, *jr), need)):
                if tb:
                    tbm[jr] = tb
    keys = sorted(jr for jr in pay if jr in tbm)
    with ThreadPoolExecutor(THREADS) as ex:
        odds = dict(zip(keys, ex.map(lambda jr: odds_fn(date, *jr), keys)))
    races = assemble(pay, tbm, odds)
    if races:
        os.makedirs(out, exist_ok=True)
        with gzip.open(os.path.join(out, f"{date}.json.gz"), "wt", encoding="utf-8") as f:
            json.dump({"date": date, "src": "official", "races": races}, f,
                      ensure_ascii=False, separators=(",", ":"))
    no = sum(1 for x in races if not x["odds"])
    log(f"  res24 {date}: {len(races)}/{len(pay)}レース（オッズ無し {no}、出走表を読んだ {len(need)}）"
        f"  {time.time() - t0:.0f}秒")
    return len(races)


def main(argv=None):
    ap = argparse.ArgumentParser(description="前節・今節の成績の材料（res24/）を公式から作る")
    ap.add_argument("--date", help="その日だけ作る（YYYYMMDD）")
    ap.add_argument("--max-days", type=int, default=4, help="まだ無い日を新しい順に何日まで作るか")
    args = ap.parse_args(argv)
    if args.date:
        build(args.date)
        return 0
    todo = missing()[:args.max_days]
    if not todo:
        print("  res24: 足りない日はありません")
    for d in todo:
        build(d)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
