#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""late.py -- 締切直前（ネット締切の90・60・30秒前）に、本番と同じ判定を「影で」やって記録する（band_howto.md §38）

★回収率が上がらない一番の理由は、判定時のオッズに最終の売上の1〜2割しか入っていないこと（§30）。
  払戻は確定オッズで決まるので、締切に近いほど確定オッズに近い条件で選べる。どこまで戻るかを測る。
  **測るだけ。通知も投票もしない。**

  対象   淡水以外の場で、本番の yosou.py が判定の入力（snap/YYYYMMDD_inputs.jsonl）を残したレース
  各時点 3連単オッズ → 本番と同じ判定（帯 p/q > PQ_MIN_GH、1着の差 MAXR1）→ 買っていた組を記録
  締切後 ネット締切の13分後に確定オッズを記録
  最後   その日のレースが終わったら、公式の払戻金一覧で結果（3連単の組と払戻）を記録
  記録は snap/YYYYMMDD_late.jsonl（git に入れない）。翌朝 snap_pack.py が odds_snap/ にまとめる

  python late.py                 # 今日（PC のタスク boat_late が朝に1回起こす。夜まで回り続ける）
  python late.py --once          # いま当てはまる時点だけ1回やって終わる（試すとき）
"""
import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import numpy as np

import features as F
import official as OF
import second as SEC
import select_rule as SR
import third as THI
import yosou as Y

OFFSETS = (90, 60, 30)        # ネット締切の何秒前に判定するか
CATCH = 25                    # その時点から何秒までなら取りに行くか（遅れたら飛ばす）
FINAL_AFTER = 13 * 60         # ネット締切の何秒後に確定オッズを取るか
FINAL_CATCH = 20 * 60
WORKERS = 4


def now_jst():
    return datetime.now(OF.JST)


def load_inputs(date):
    """{(jcd, rno): (lanes, meta)}。同じレースが何度もあれば最後のもの"""
    out = {}
    try:
        with open(os.path.join(Y.SNAP_DIR, f"{date}_inputs.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    out[(int(r["jcd"]), int(r["rno"]))] = (r["lanes"], r["meta"])
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    return out


def probs(lanes, meta, odds, model, feats, m2, m3):
    """yosou.py の main と同じ見立て。(q, q1, p1, 3連単120組の確率) か {"err": 理由}

    ★h3.py（band_howto.md §39-3）も同じ見立てを使う。ここ1か所で作る"""
    q, q1 = F.market_probs(odds)
    if q is None:
        return {"err": "オッズが読めない"}
    X = F.build_race(lanes, meta, q1, feats=feats)
    raw = np.asarray(model.predict(X), dtype=float)
    p1 = raw / raw.sum()
    cp = F.trifecta(p1, q)
    if m2 is None or m3 is None:
        return {"err": "補正モデルが読めない"}
    qa = np.asarray(q, float)
    g = SEC.gmatrix(m2, lanes, meta, qa, F.FIRST, Y.SEC_IDX)
    cpg = cp * g[F.FIRST, Y.SEC_IDX] * THI.hvector(m3, lanes, meta, qa, F.FIRST, Y.SEC_IDX, Y.THI_IDX)
    return q, q1, p1, cpg / cpg.sum()


def judge(lanes, meta, odds, model, feats, m2, m3):
    """yosou.py の main と同じ判定。買っていた組（MAXR1 で見送ったぶんは held）を返す"""
    got = probs(lanes, meta, odds, model, feats, m2, m3)
    if isinstance(got, dict):
        return got
    q, q1, p1, cpg = got
    buy = SR.pick(q, cpg, SR.PQ_MIN_GH)
    r1_pass, r1 = SR.r1_ok(p1, q1)
    rec = {"r1": round(float(r1), 4),
           "pq": {F.COMBOS[i]: round(float(cpg[i] / q[i]), 3) for i in buy}}
    if buy and not r1_pass:
        rec["buy"], rec["held"] = [], [F.COMBOS[i] for i in buy]
    else:
        rec["buy"] = [F.COMBOS[i] for i in buy]
    return rec


def schedule(date, closes):
    """[(時刻, jcd, rno, off)]。off は「ネット締切の何秒前か」（確定オッズは負の数）"""
    d = datetime.strptime(date, "%Y%m%d").replace(tzinfo=OF.JST)
    out = []
    for js, times in (closes or {}).items():
        jcd = int(js)
        if not times or jcd in SR.TANSUI:
            continue
        for rno, hhmm in enumerate(times, start=1):
            try:
                hh, mm = (int(x) for x in OF.net_close(hhmm).split(":"))
            except (ValueError, AttributeError):
                continue
            t_net = d.replace(hour=hh, minute=mm)
            for off in OFFSETS:
                out.append((t_net - timedelta(seconds=off), jcd, rno, off))
            out.append((t_net + timedelta(seconds=FINAL_AFTER), jcd, rno, -FINAL_AFTER))
    return sorted(out)


def write(date, row):
    os.makedirs(Y.SNAP_DIR, exist_ok=True)
    with open(os.path.join(Y.SNAP_DIR, f"{date}_late.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def one(date, jcd, rno, off, inputs, mdl):
    odds = OF.fetch_odds(date, jcd, rno, verbose=False)
    row = {"t": now_jst().strftime("%H:%M:%S"), "jcd": jcd, "rno": rno, "off": off,
           "odds": None if not odds else [None if o is None else float(o) for o in odds]}
    if off < 0:
        row["final"] = True
    elif odds and (jcd, rno) in inputs:
        lanes, meta = inputs[(jcd, rno)]
        try:
            row["judge"] = judge(lanes, meta, odds, *mdl)
        except Exception as e:                # 測るだけなので、判定が転んでも次へ
            row["judge"] = {"err": type(e).__name__}
    return row


def results(date):
    """公式の払戻金一覧から {"jcd-rno": [組, 払戻]}"""
    import settle as ST
    km = ST.official_kmap(date) or {}
    return {f"{j}-{r}": [c, p] for (j, r), (c, p) in km.items()}


def run(date, once=False, log=print):
    model, feats = Y.load_model()
    m2, m3 = SEC.load(Y.MODEL_DIR), THI.load(Y.MODEL_DIR)
    mdl = (model, feats, m2, m3)
    done = set()
    last_closes = None
    while True:
        now = now_jst()
        closes = Y._load(f"{Y.CACHE_DIR}/close_{date}.json", {}) or {}
        plan = schedule(date, closes)
        if closes != last_closes:
            log(f"{now:%H:%M:%S} 締切時刻 {sum(1 for v in closes.values() if v)}場  予定 {len(plan)}回")
            last_closes = closes
        jobs = []
        for due, jcd, rno, off in plan:
            k = (jcd, rno, off)
            if k in done:
                continue
            catch = FINAL_CATCH if off < 0 else CATCH
            if now < due:
                continue
            done.add(k)
            if (now - due).total_seconds() <= catch:
                jobs.append(k)
        if jobs:
            inputs = load_inputs(date)
            with ThreadPoolExecutor(WORKERS) as ex:
                rows = list(ex.map(lambda k: one(date, *k, inputs, mdl), jobs))
            for r in rows:
                write(date, r)
                j = r.get("judge") or {}
                log(f"{r['t']} {r['jcd']:02d}場{r['rno']}R {'確定' if r.get('final') else str(r['off']) + '秒前'}"
                    + (f"  買い {' '.join(j['buy'])}" if j.get("buy") else "")
                    + (f"  見送り(1着の差) {' '.join(j['held'])}" if j.get("held") else ""))
        left = [p for p in plan if (p[1], p[2], p[3]) not in done]
        if once or (plan and not left):
            break
        if not plan and now.hour >= 22:
            break                              # 締切時刻が無いまま夜になった（開催なし・取れない）
        time.sleep(2)
    if plan and not once:
        res = results(date)
        write(date, {"t": now_jst().strftime("%H:%M:%S"), "results": res})
        log(f"結果 {len(res)}レース")


def main():
    ap = argparse.ArgumentParser(description="締切直前の判定を影でやって記録する（測るだけ）")
    ap.add_argument("--date", default=None)
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    date = args.date or now_jst().strftime("%Y%m%d")
    run(date, once=args.once, log=lambda m: print(m, flush=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
