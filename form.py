#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""form.py -- 選手ごとの「相手と枠を加味した成績」を節ごとにまとめる（v23 の §44 の補正の材料。band_howto.md §44）

  走ごとに  3着内（1か0）− 市場の3着内確率（確定3連単オッズから。相手の強さ・枠・モーターを市場が見込んだぶん）
  を出し、選手ごと・節ごとに足す。節は「同じ場に続けて（2日以内の間で）出た日」（§44-1 と同じ）。
  v23 は今日の場と日付から、どれが今節でどれが前2節かを決める（今節の前日まで → 44c、前2節 → 44b）。

  材料: 〜2026-11-17 … Kファイル（登録番号・着順）＋ raw（確定オッズ。rawsrc で raw24 も読む）
        2026-11-18〜 … res24/（公式の出走表・払戻金一覧・確定オッズ。res24.py）
  数える走: 着順のついた走（Kファイル）。res24 は F・欠場が分からないので、3着内でなければ0として数える。
           オッズの無いレースは数えない。

  form/latest.json  {"date": 入れた最後の日, "made": 作った時刻, "cover": 最後の日から切れ目なくそろっている日数,
                     "racers": {登録番号: [[場, 初日, 最終日, 走数, 合計], ...]},
                     "sd": {登録番号: [スローの走数, 合計, ダッシュの走数, 合計]}, "sd_days": sd に入れた日数}
                    節は古い順に直近 KEEP 個。合計は (3着内 − 市場の3着内確率) の和
                    ★sd は §48（スロー・ダッシュ別の得意）: 直近 SD_WIN 日の (3着内 − 進入コースの平均) の和。
                      スロー = 1〜3コース、ダッシュ = 4〜6コース。res24 は進入が分からないので枠で代える（98% は同じ）

  python form.py --kfile ../v22/kfile --raw ../v22/raw          # 昨日までの DAYS 日ぶん
"""
import argparse
import gzip
import json
import os
from datetime import date as Date, datetime, timedelta, timezone

import numpy as np

import features as F
import rawsrc as RS

OUT = "form/latest.json"
RES24 = "res24"
DAYS = 400                 # さかのぼる日数（長く休んだ選手の前2節もおさまるように。motor.py と同じ）
KEEP = 3                   # 選手ごとに残す節の数（今節＋前2節）
GAP = 2                    # 同じ場でこの日数以内の間なら同じ節
SD_WIN = 365               # §48 スロー・ダッシュ別の成績に入れる日数
COURSE3 = (0.8238, 0.5794, 0.5526, 0.4823, 0.3776, 0.2227)   # コースごとの3着内率（Kファイル 2024/03〜2026/11。検証と同じ値）
JST = timezone(timedelta(hours=9))
CIDX = np.array([[int(x) - 1 for x in c.split("-")] for c in F.COMBOS])


def q3_from_odds(odds):
    """確定3連単オッズ120点 → 6艇の市場の3着内確率。そろっていなければ None"""
    if not odds or len(odds) != 120:
        return None
    try:
        o = np.array(odds, float)
    except (TypeError, ValueError):
        return None
    if not np.all(np.isfinite(o)) or np.any(o <= 0):
        return None
    q = 1.0 / o
    q /= q.sum()
    q3 = np.zeros(6)
    for j in range(3):
        np.add.at(q3, CIDX[:, j], q)
    return q3


def _gz(path):
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def runs_kfile(kd, raw):
    """Kファイル1日ぶん → [(登録番号, 場, 3着内 or None, 市場の3着内確率 or None, 進入コース or 0)]。
    3着内が None の走（F・L・失格・欠場）とオッズの無い走は、節の区切りにだけ使う"""
    od = {}
    for r in (raw or {}).get("races") or []:
        q3 = q3_from_odds(r.get("odds"))
        if q3 is not None:
            od[(int(r["jcd"]), int(r["rno"]))] = q3
    out = []
    for r in (kd or {}).get("races") or []:
        q3 = od.get((int(r["jcd"]), int(r["rno"])))
        for e in r.get("entries") or []:
            if not e.get("toban"):
                continue
            ch = str(e.get("chaku") or "")
            fin = int(ch) if ch.isdigit() and 1 <= int(ch) <= 6 else None
            lane = int(e["lane"])
            out.append((int(e["toban"]), int(r["jcd"]),
                        None if fin is None else int(fin <= 3),
                        None if q3 is None else float(q3[lane - 1]), int(e.get("course") or 0)))
    return out


def runs_res24(rd):
    """res24 1日ぶん → runs_kfile と同じ形。3着内は3連単の組から、進入は枠で代える"""
    out = []
    for r in (rd or {}).get("races") or []:
        tb = r.get("toban") or []
        hit = str(r.get("hit") or "")
        top = {int(x) for x in hit.split("-") if x.isdigit()}
        if len(tb) != 6 or len(top) != 3:
            continue
        q3 = q3_from_odds(r.get("odds"))
        for b in range(6):
            if tb[b]:
                out.append((int(tb[b]), int(r["jcd"]), int((b + 1) in top),
                            None if q3 is None else float(q3[b]), b + 1))
    return out


def load_days(kfile_dir, raw_dir, res_dir, end, days):
    """end（含む）から days 日ぶん。{日付(int): runs}。Kファイルがある日はそれ、無ければ res24"""
    out = {}
    for k in range(days):
        d = (end - timedelta(days=k)).strftime("%Y%m%d")
        kd = _gz(os.path.join(kfile_dir, f"{d}.json.gz")) if kfile_dir else None
        if kd and kd.get("races"):
            out[int(d)] = runs_kfile(kd, RS.load_raw(raw_dir, d))
            continue
        rd = _gz(os.path.join(res_dir, f"{d}.json.gz")) if res_dir else None
        if rd and rd.get("races"):
            out[int(d)] = runs_res24(rd)
    return out


def _ord(d):
    return Date(d // 10000, d // 100 % 100, d % 100).toordinal()


def blocks(day_runs, keep=KEEP):
    """{日付: runs} → {登録番号: [[場, 初日, 最終日, 走数, 合計], ...]}（古い順に直近 keep 個）"""
    per = {}
    for d in sorted(day_runs):
        for tb, j, top, q in (x[:4] for x in day_runs[d]):
            bl = per.setdefault(tb, [])
            if not bl or bl[-1][0] != j or _ord(d) - _ord(bl[-1][2]) > GAP:
                bl.append([j, d, d, 0, 0.0])
            b = bl[-1]
            b[2] = d
            if top is not None and q is not None:
                b[3] += 1
                b[4] += top - q
    return {str(tb): [[j, s, e, n, round(x, 4)] for j, s, e, n, x in bl[-keep:]] for tb, bl in per.items()}


def styles(day_runs, win=SD_WIN):
    """{日付: runs} → ({登録番号: [スローの走数, 合計, ダッシュの走数, 合計]}, 入れた日数)。最後の日から win 日ぶん（§48）"""
    if not day_runs:
        return {}, 0
    last, per, nd = _ord(max(day_runs)), {}, 0
    for d, runs in day_runs.items():
        if last - _ord(d) >= win:
            continue
        nd += 1
        for r in runs:
            c = r[4] if len(r) > 4 else 0
            if r[2] is None or not 1 <= c <= 6:
                continue
            v = per.setdefault(r[0], [0, 0.0, 0, 0.0])
            k = 0 if c <= 3 else 2
            v[k] += 1
            v[k + 1] += r[2] - COURSE3[c - 1]
    return {str(tb): [a, round(x, 3), b, round(y, 3)] for tb, (a, x, b, y) in per.items()}, nd


def build(kfile_dir, raw_dir, res_dir=RES24, end=None, days=DAYS):
    end = end or (datetime.now(JST).date() - timedelta(days=1))
    dr = load_days(kfile_dir, raw_dir, res_dir, end, days)
    if not dr:
        return None
    sd, nd = styles(dr)
    return {"date": str(max(dr)), "made": datetime.now(JST).isoformat(timespec="seconds"),
            "days": len(dr), "cover": cover(dr), "racers": blocks(dr), "sd": sd, "sd_days": nd}


def cover(day_runs):
    """最後の日から切れ目なくそろっている日数（1日だけの休みはつなぐ。2日続けて無ければそこで切る）。
    ★res24 の取り戻し（11/18〜）が途中のあいだは前2節が抜けるので、v23 はこれが COVER_MIN 日に満たなければ使わない"""
    if not day_runs:
        return 0
    last = _ord(max(day_runs))
    have = {_ord(d) for d in day_runs}
    k = miss = 0
    while True:
        if last - k in have:
            miss = 0
        else:
            miss += 1
            if miss >= 2:
                return k - 1
        k += 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="選手ごとの相手と枠を加味した成績（form/latest.json）")
    ap.add_argument("--kfile", default="../v22/kfile")
    ap.add_argument("--raw", default="../v22/raw")
    ap.add_argument("--res24", default=RES24)
    ap.add_argument("--days", type=int, default=DAYS)
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args(argv)
    doc = build(args.kfile, args.raw, args.res24, days=args.days)
    if not doc:
        print("  form: 材料がありません")
        return 1
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    print(f"  form {doc['date']}: {len(doc['racers'])}人（{doc['days']}日ぶん）→ {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
