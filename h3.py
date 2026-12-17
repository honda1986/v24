#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""h3.py -- v23 の勝負を v24 の見立てで間引いたらどうなるかを記録する（band_howto.md §39-3。測るだけ）

§39 の③「v23 の勝負の組のうち、v24 も割安と見る組（p24/q ≥ 1.00）だけを払戻均等で買い直す」を、
本番の記録だけで後から作る。**通知も投票もしない。v23 の勝負も変えない。**

  v23 の勝負 : v23 の yosou/days/YYYYMMDD.json（勝負のレース・買う組・結果）
  v24 の見立て: odds_snap/YYYYMMDD.json.gz の判定の入力（inputs）と、そのレースで v24 が最後に見た回のオッズ（rows）
               → late.probs（本番と同じ作り）で120組の確率 p24 と市場の確率 q
  比べるもの  : 同じ回のオッズで
                 base … v23 の買う組を全部、払戻均等で1万円（いまの勝負）
                 h3   … そのうち p24/q ≥ KEEP_PQ の組だけを、払戻均等で1万円（残らなければ見送り）
               v23 … 本番の v23 が記録した金額と払戻（参考。オッズの時点が違う）
  払戻        : v23 が記録した結果（公式の3連単の払戻）。返還のあったレースは外す

  python h3.py --v23 ../v23/yosou/days     # START から昨日までを全部作り直して stats/h3.json に書く
  （PC の runner motor が毎朝 snap_pack.py のあとに呼ぶ）
"""
import argparse
import gzip
import json
import os
import sys
from datetime import datetime, timedelta

import features as F
import late as L
import official as OF
import second as SEC
import third as THI
import yosou as Y

START = "20261210"       # v24 が判定の入力（inputs）を残し始めた日
KEEP_PQ = 1.00           # §39-1 で決めた値。動かさない
BUDGET = 10000           # v23 の勝負と同じ（1万円を払戻均等に配る）
TANSUI = {1, 2, 5, 10, 11, 12, 13, 21, 23}


def alloc(combos, odds):
    """[(組, 金額)]。払戻が均等になるよう1万円を配り、100円単位に丸める（v23 の make_buy と同じ）"""
    if not combos:
        return []
    inv = [1.0 / odds[F.CIX[c]] for c in combos]
    s = sum(inv)
    return [(c, int(round(BUDGET * v / s / 100)) * 100) for c, v in zip(combos, inv)]


def settle(bets, hit, pay):
    """[金額, 払戻]"""
    cost = sum(y for _, y in bets)
    ret = sum(y for c, y in bets if c == hit) * pay / 100.0
    return [cost, round(ret, 1)]


def last_row(rows, jcd, rno):
    """そのレースで v24 が最後に見た回（3連単オッズ120個がそろっているもの）"""
    best = None
    for r in rows:
        if "x" in r or int(r.get("jcd", 0)) != jcd or int(r.get("rno", 0)) != rno:
            continue
        od = r.get("odds") or []
        if len(od) != 120:
            continue
        if best is None or str(r.get("t", "")) > str(best.get("t", "")):
            best = r
    return best


def load_snap(snap_dir, date):
    p = os.path.join(snap_dir, f"{date}.json.gz")
    try:
        with gzip.open(p, "rt", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def one_day(date, day, snap, mdl):
    """(races, pending, missing)"""
    races, pending, missing = [], [], []
    rows = (snap or {}).get("rows") or []
    inputs = {(int(x["jcd"]), int(x["rno"])): x for x in (snap or {}).get("inputs") or []}
    for v in day.get("venues") or []:
        jcd = int(v["jcd"])
        for r in v.get("races") or []:
            if not r.get("shobu") or not r.get("buy"):
                continue
            rno = int(r["rno"])
            key = {"date": date, "jcd": jcd, "rno": rno}
            if jcd in TANSUI:
                continue
            if snap is None:
                missing.append(dict(key, why="判定時オッズのまとめが無い"))
                continue
            row, inp = last_row(rows, jcd, rno), inputs.get((jcd, rno))
            if row is None or inp is None:
                missing.append(dict(key, why="v24 の判定が無い"))
                continue
            got = L.probs(inp["lanes"], inp["meta"], row["odds"], *mdl)
            if isinstance(got, dict):
                missing.append(dict(key, why=got["err"]))
                continue
            q, _, _, cp = got
            res = r.get("result") or {}
            if not res.get("hit") or res.get("pay") is None:
                pending.append(key)
                continue
            if res.get("henkan"):
                missing.append(dict(key, why="返還あり"))
                continue
            buy = [b["c"] for b in r["buy"] if b.get("c") in F.CIX]
            pq = {c: round(float(cp[F.CIX[c]] / q[F.CIX[c]]), 3) for c in buy}
            keep = [c for c in buy if pq[c] >= KEEP_PQ]
            hit, pay = res["hit"], float(res["pay"])
            races.append(dict(
                key, t=row.get("t"), left=row.get("left"), hit=hit, pay=pay, pq=pq, keep=keep,
                base=settle(alloc(buy, row["odds"]), hit, pay),
                h3=settle(alloc(keep, row["odds"]), hit, pay),
                v23=[float(res.get("cost") or 0), float(res.get("ret") or 0)]))
    return races, pending, missing


def summary(races):
    out = {"n": len(races)}
    for k in ("base", "h3", "v23"):
        cost = sum(x[k][0] for x in races)
        ret = sum(x[k][1] for x in races)
        out[k] = {"cost": cost, "ret": round(ret, 1), "roi": round(ret / cost, 4) if cost else None,
                  "races": sum(1 for x in races if x[k][0] > 0),
                  "hits": sum(1 for x in races if x[k][1] > 0)}
    return out


def dates(frm, to):
    d = datetime.strptime(frm, "%Y%m%d")
    end = datetime.strptime(to, "%Y%m%d")
    while d <= end:
        yield d.strftime("%Y%m%d")
        d += timedelta(days=1)


def run(v23_days, snap_dir="odds_snap", out="stats/h3.json", frm=START, to=None, mdl=None, log=print):
    if not os.path.isdir(v23_days):
        log(f"h3: v23 の記録が無いので作りません（{v23_days}）")
        return None
    to = to or (datetime.now(OF.JST) - timedelta(days=1)).strftime("%Y%m%d")
    if mdl is None:
        model, feats = Y.load_model()
        mdl = (model, feats, SEC.load(Y.MODEL_DIR), THI.load(Y.MODEL_DIR))
    races, pending, missing = [], [], []
    for d in dates(frm, to):
        p = os.path.join(v23_days, f"{d}.json")
        if not os.path.exists(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                day = json.load(f)
        except (OSError, ValueError):
            continue
        a, b, c = one_day(d, day, load_snap(snap_dir, d), mdl)
        races += a; pending += b; missing += c
    obj = {"updated": datetime.now(OF.JST).isoformat(timespec="seconds"),
           "rule": f"v23 の勝負の組のうち p24/q ≥ {KEEP_PQ:.2f} の組だけを払戻均等で買い直す（band_howto.md §39-3）",
           "from": frm, "to": to, "sum": summary(races),
           "races": races, "pending": pending, "missing": missing}
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, out)
    s = obj["sum"]
    roi = {k: (f"{s[k]['roi']:.1%}" if s[k]["roi"] is not None else "-") for k in ("base", "h3", "v23")}
    log(f"h3: {frm}〜{to} 勝負 {s['n']}レース  いまの勝負 {roi['base']} / 間引き {roi['h3']}"
        f"（本番の v23 {roi['v23']}）  結果待ち {len(pending)}  対象外 {len(missing)}")
    return obj


def main():
    ap = argparse.ArgumentParser(description="v23 の勝負を v24 の見立てで間引いたらを記録する（測るだけ）")
    ap.add_argument("--v23", default=os.path.join("..", "v23", "yosou", "days"),
                    help="v23 の yosou/days（PC では runner と同じ ../v23）")
    ap.add_argument("--snap", default="odds_snap")
    ap.add_argument("--out", default=os.path.join("stats", "h3.json"))
    ap.add_argument("--from", dest="frm", default=START)
    ap.add_argument("--to", default=None)
    args = ap.parse_args()
    run(args.v23, args.snap, args.out, args.frm, args.to, log=lambda m: print(m, flush=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
