#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""h1.py -- v24 の帯を v23 の見立てで絞ったらどうなるかを記録する（band_howto.md §39-4。測るだけ）

§39 の①「v24 の帯の組のうち、v23 も割安と見る組（p23/q ≥ 1.00）だけ買う」を、本番の記録だけで後から作る。
**通知も投票もしない。v24 の帯も変えない。**

  v24 の帯   : history.json の picks（本番で買った組。q は判定時の市場の確率、結果と払戻も入っている）
  v23 の見立て: v23 の yosou/days/YYYYMMDD.json のそのレースの combos（v23 の確率の上位8組）
               上位8組に無い組は、8番目の確率より小さい。8番目が q より小さければ p23/q < 1 と分かる
               （帯の q は 0.12 以上、8番目はふつう 0.05 前後）。分からなければ対象外
  比べるもの  : base … 帯の組を全部（いまの v24。1点100円）／ h1 … そのうち p23/q ≥ KEEP_PQ の組だけ

  python h1.py --v23 ../v23/yosou/days     # START から昨日までを作り直して stats/h1.json に書く
  （PC の runner motor が毎朝 settle.py のあとに呼ぶ）
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta

import official as OF

START = "20261024"       # history.json の帯の記録が残っている最初の日
KEEP_PQ = 1.00           # §39-1 で決めた値。動かさない


def p23_ratio(race23, combo, q):
    """(p23/q, 理由)。上位8組に無く、8番目の確率が q より小さければ (None, "上位8組の外") で keep しない。
    分からなければ (None, 対象外の理由)"""
    combos = race23.get("combos") or []
    m = {z.get("c"): float(z.get("p") or 0) for z in combos}
    if combo in m:
        return m[combo] / q, None
    if len(m) >= 8 and min(m.values()) < q * KEEP_PQ:
        return None, "上位8組の外"
    return None, "v23 の見立てが分からない"


def load_day(v23_days, date):
    """{(jcd, rno): race}"""
    try:
        with open(os.path.join(v23_days, f"{date}.json"), encoding="utf-8") as f:
            day = json.load(f)
    except (OSError, ValueError):
        return None
    return {(int(v["jcd"]), int(r["rno"])): r for v in day.get("venues") or [] for r in v.get("races") or []}


def collect(history, v23_days, frm, to):
    """(bets, pending, missing)"""
    bets, pending, missing = [], [], []
    for d in history.get("days") or []:
        date = d.get("date", "")
        if not (frm <= date <= to):
            continue
        races23 = None
        for p in d.get("picks") or []:
            jcd, rno = int(p["jcd"]), int(p["rno"])
            key = {"date": date, "jcd": jcd, "rno": rno}
            if p.get("hit") is None or not p.get("combo"):
                pending.append(key)
                continue
            if races23 is None:
                races23 = load_day(v23_days, date) or {}
            r23 = races23.get((jcd, rno))
            for b in p.get("buys") or []:
                c, q = b.get("combo"), float(b.get("q") or 0)
                if not c or q <= 0:
                    continue
                if r23 is None:
                    missing.append(dict(key, combo=c, why="v23 の予想が無い"))
                    continue
                ratio, why = p23_ratio(r23, c, q)
                if ratio is None and why != "上位8組の外":
                    missing.append(dict(key, combo=c, why=why))
                    continue
                won = c == p["combo"]
                bets.append(dict(key, combo=c, q=q, pq24=b.get("pq"),
                                 pq23=None if ratio is None else round(ratio, 3),
                                 keep=bool(ratio is not None and ratio >= KEEP_PQ),
                                 hit=won, ret=float(p.get("pay") or 0) if won else 0.0))
    return bets, pending, missing


def summary(bets):
    out = {"n": len(bets)}
    for k, sel in (("base", bets), ("h1", [b for b in bets if b["keep"]])):
        ret = sum(b["ret"] for b in sel)
        out[k] = {"bets": len(sel), "hits": sum(1 for b in sel if b["hit"]), "cost": 100 * len(sel),
                  "ret": ret, "roi": round(ret / (100 * len(sel)), 4) if sel else None}
    return out


def run(v23_days, history="history.json", out="stats/h1.json", frm=START, to=None, log=print):
    if not os.path.isdir(v23_days):
        log(f"h1: v23 の記録が無いので作りません（{v23_days}）")
        return None
    to = to or (datetime.now(OF.JST) - timedelta(days=1)).strftime("%Y%m%d")
    try:
        with open(history, encoding="utf-8") as f:
            h = json.load(f)
    except (OSError, ValueError) as e:
        log(f"h1: history.json が読めません: {e}")
        return None
    bets, pending, missing = collect(h, v23_days, frm, to)
    obj = {"updated": datetime.now(OF.JST).isoformat(timespec="seconds"),
           "rule": f"v24 の帯の組のうち p23/q ≥ {KEEP_PQ:.2f} の組だけ買う（band_howto.md §39-4）",
           "from": frm, "to": to, "sum": summary(bets),
           "bets": bets, "pending": pending, "missing": missing}
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, out)
    s = obj["sum"]
    roi = {k: (f"{s[k]['roi']:.1%}" if s[k]["roi"] is not None else "-") for k in ("base", "h1")}
    log(f"h1: {frm}〜{to} 帯 {s['base']['bets']}点 {roi['base']} / 絞り {s['h1']['bets']}点 {roi['h1']}"
        f"  結果待ち {len(pending)}  対象外 {len(missing)}")
    return obj


def main():
    ap = argparse.ArgumentParser(description="v24 の帯を v23 の見立てで絞ったらを記録する（測るだけ）")
    ap.add_argument("--v23", default=os.path.join("..", "v23", "yosou", "days"),
                    help="v23 の yosou/days（PC では runner と同じ ../v23）")
    ap.add_argument("--history", default="history.json")
    ap.add_argument("--out", default=os.path.join("stats", "h1.json"))
    ap.add_argument("--from", dest="frm", default=START)
    ap.add_argument("--to", default=None)
    args = ap.parse_args()
    run(args.v23, args.history, args.out, args.frm, args.to, log=lambda m: print(m, flush=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
