#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""yosou.py -- v24 の本体。10分ごとに動き、締切30分以内のレースだけ処理する。

■ v23 との決定的な違い
  オッズがモデルの入力になった。だから朝にまとめて予想して通知を予約する形は使えない。
  展示が出て(締切30〜40分前)、オッズが動いてから予想する。

■ 1回の実行でやること
  1. 淡水9場は最初から見ない            → リクエスト0
  2. 締切まで 4〜30分 のレースを拾う      → 締切時刻は1日1回だけ取ってキャッシュ
  3. 直前情報を取り、波・風で足切り       → 落ちればオッズを取らない
  4. オッズを取り、予想して買い目を決める
  5. 買い目があれば ntfy に即時通知し、通知済みとして記録する

■ 足切りの順番が大事
  淡水(場番だけで分かる) → 波・風(1リクエスト) → オッズ(1リクエスト)
  この順にすると、10分の実行時間に収まる。逆にすると間に合わない。

■ ログの読み方
  「特徴量 57個」でなければモデルが古い
  「モーター純度 …人」が出ていなければ motor.py が走っていない → 異常終了する
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime

import numpy as np

import features as F
import history_io as HIO
import official as OF
import beforeinfo as BI
import racecard as RC
import officialcard as OC
import officialsetsu as OS
import oddsx as OX
import select_rule as SR
import second as SEC
import third as THI

# 3連単120通りの「2着の艇」。features.FIRST と対になる並び。
SEC_IDX = __import__("numpy").array([int(c[2]) - 1 for c in
                                     __import__("features").COMBOS])
THI_IDX = __import__("numpy").array([int(c[4]) - 1 for c in
                                     __import__("features").COMBOS])
import tokuten as TK          # v23 から流用(無改造)

SITE = "history.json"      # 予想サイト(index.html)が読む
MODEL_DIR = "model"
CACHE_DIR = "cache"
STATE_DIR = "state"
# ★2026-09-21: 30 → 15 に狭めた。
#   広い窓は「3分おきに8〜9回オッズを取り直し、どこか1回でも p/q が閾値を
#   超えたら買う」形になっていて、実質「9回の最大値」を拾っていた。
#   実測（history.json 94点）では 通知時→確定で オッズ中央 0.962倍・
#   p/q 中央 1.111→1.087・61%の点が下がり、**確定オッズでも基準を満たしたまま
#   なのは53%**。つまり残り47%は「たまたま高かった瞬間」を拾っていた。
#   バックテストは確定オッズ1回で判定しているので、締切に寄せるほど近づく。
#   ★狭めると1レースを見る回数が 8〜9回 → 3〜4回 に減り、買い目も減る。
#     そのぶん PQ_MIN_GH を 1.15 → 1.14 に下げて相殺した（band_howto.md §15）。
WIN_HI = 15        # 締切まで何分以内を対象にするか
# ★2026-09-21: 4 → 2 に下げた（ユーザー判断）。窓が 4〜15分 → 2〜15分 になり、
#   1レースを見る回数が 3〜4回 → 4〜5回 に増える。オッズがより確定に近い時点で
#   拾えるぶん、band_howto.md §15 の狙い（目減りを減らす）とも向きが同じ。
#   ★ここは「間に合うか」で決める値で、成績で決める値ではない。
#     left はネット締切（本場締切の3分前。official.NET_LEAD）までの分数なので、
#     2 は本場締切の5分前にあたる。判定してから通知までに10〜30秒かかるので、
#     実際に手元に届くのはネット締切の1〜2分前。
#     ・auto_bet は poll_seconds=120 なので、1周ぶん取りこぼすと間に合わない
#     ・手で投票するなら2分はかなり厳しい
#     取りこぼしが出るようなら 3 に戻すこと。
WIN_LO = 2         # これより締切が近いレースは投票が間に合わないので見送る
BET_YEN = 100      # 1点あたりの賭け金
VENUE = {1: "桐生", 2: "戸田", 3: "江戸川", 4: "平和島", 5: "多摩川", 6: "浜名湖",
         7: "蒲郡", 8: "常滑", 9: "津", 10: "三国", 11: "びわこ", 12: "住之江",
         13: "尼崎", 14: "鳴門", 15: "丸亀", 16: "児島", 17: "宮島", 18: "徳山",
         19: "下関", 20: "若松", 21: "芦屋", 22: "福岡", 23: "唐津", 24: "大村"}


# ---------------------------------------------------------------- 入出力
def _load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


SNAP_DIR = "snap"


def snap_inputs(date, jcd, rno, lanes, meta):
    """判定の入力（出走表・今節・展示・気象。オッズ以外の全部）を snap/YYYYMMDD_inputs.jsonl に1行足す。

    ★late.py（band_howto.md §38）が、締切直前のオッズで本番と同じ判定を影でやるために使う。
      git には入れない（翌朝 snap_pack が odds_snap/ にまとめる）。失敗しても予想は止めない。
    """
    try:
        os.makedirs(SNAP_DIR, exist_ok=True)
        row = {"jcd": int(jcd), "rno": int(rno), "lanes": lanes, "meta": meta}
        with open(f"{SNAP_DIR}/{date}_inputs.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":"), default=str) + "\n")
    except (OSError, TypeError, ValueError) as e:
        print(f"  (判定の入力の記録に失敗: {e})")


def snap_odds(date, jcd, rno, left, odds, done=False):
    """判定に使ったオッズ120個を snap/YYYYMMDD.jsonl に1行足す。

    ★バックテストは確定オッズで判定しているが、本番は締切2〜15分前の
      オッズで判定する（band_howto.md §15）。その差を後から測るための記録。
      買った組だけでなく、見たレースは全部残す。
    ★git には入れない（3分おきに commit すると履歴が膨らむ）。
      翌朝 runner.py motor が snap_pack.py で1日1ファイルにまとめて保存する。
      記録に失敗しても予想は止めない。
    """
    try:
        os.makedirs(SNAP_DIR, exist_ok=True)
        row = {"t": datetime.now(OF.JST).strftime("%H:%M:%S"), "jcd": int(jcd),
               "rno": int(rno), "left": None if left is None else int(left),
               "odds": [None if o is None else float(o) for o in odds]}
        if done:
            row["done"] = True          # 本番はもう買い終えたレース（記録だけ）
        with open(f"{SNAP_DIR}/{date}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")
    except (OSError, TypeError, ValueError) as e:
        print(f"  (オッズの記録に失敗: {e})")


def snap_x(date, jcd, rno, left, x):
    """3連単以外の賭式の判定時オッズを snap/ に1行足す（"x" の行。band_howto.md §30）。
    3連単の行とは別にして、bt_snap.py などはこれまでどおり読めるようにする"""
    try:
        os.makedirs(SNAP_DIR, exist_ok=True)
        row = {"t": datetime.now(OF.JST).strftime("%H:%M:%S"), "jcd": int(jcd),
               "rno": int(rno), "left": None if left is None else int(left), "x": x}
        with open(f"{SNAP_DIR}/{date}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")
    except (OSError, TypeError, ValueError) as e:
        print(f"  (他の賭式のオッズの記録に失敗: {e})")


def prune(date):
    """当日ぶん以外のキャッシュと通知記録を消す。

    cache/ はリポジトリに残す(10分ごとの実行で締切時刻と出走表を取り直さないため)。
    残しっぱなしだと膨らむので、日付が変わったら古いぶんを捨てる。
    """
    for d, pat in ((CACHE_DIR, ("close_", "card_", "rc_")),
                   (STATE_DIR, ("notified_",))):
        for name in os.listdir(d) if os.path.isdir(d) else []:
            if name.startswith(pat) and date not in name:
                try:
                    os.remove(f"{d}/{name}")
                except OSError:
                    pass


def load_model():
    import lightgbm as lgb
    feats = _load(f"{MODEL_DIR}/features.json")
    if feats is None:
        sys.exit(f"{MODEL_DIR}/features.json がありません。train.py で作ってください")
    # ★モデルが要求する並びで特徴量を作る。features.py に新しいものを足しても、
    #   古いモデルはそれを受け取らないまま動き続ける（2026-09-23）。
    #   ただし「features.py が知らない名前」がモデル側にあれば必ず止める。
    #   黙って NaN で埋めると、ずれたまま予想が出て気づけない。
    unknown = [f for f in feats if f not in F.FEATS]
    if unknown:
        sys.exit("★モデルの特徴量を features.py が作れません: "
                 f"{unknown[:5]}。学習し直してください")
    extra = len(F.FEATS) - len(feats)
    print(f"{datetime.now(OF.JST):%Y%m%d} の予想を作ります (特徴量 {len(feats)}個"
          + (f" / features.py には {extra}個 多くあります。"
             "学習し直すと使われます" if extra > 0 else "") + ")")
    return lgb.Booster(model_file=f"{MODEL_DIR}/lgb_mf.txt"), feats


def load_motor(path="motor/latest.json"):
    """モーター純度。無ければ異常終了する。

    v23 では取れなくても予想が出てしまい、気づけなかった(メモ §1)。v24 では落とす。
    """
    j = _load(path)
    v = {str(k): float(x) for k, x in ((j or {}).get("values") or {}).items()}
    if not v:
        sys.exit("★モーター純度が取れません。motor.py が走っていません")
    d = str(j.get("date") or "")
    today = datetime.now(OF.JST).date()
    try:
        age = (today - datetime.strptime(d, "%Y%m%d").date()).days
    except ValueError:
        sys.exit(f"★モーター純度の日付が読めません: {d!r}")
    # ★古い純度は「欠測」ではなく「間違った数字」になる。mot_pure は登録番号で
    #   引くが、節が変われば同じ選手が別のモーターに乗る（motor.py は直近7日で
    #   絞っている）。日付を見ないと、壊れたまま静かに動き続ける。
    if age > 3:
        # ★2026-12-09〜: 公式の Kファイル置き場が自動の取得を 403 で断るようになり（GitHub も PC も）、
        #   モーター純度を作り直せない。止めると予想が丸ごと出ないので、純度は空欄（NaN）で予想する。
        #   モデルでの重要度は 1着0.3% / 2着0.7% / 3着0.8%（band_howto.md §37）。各レースの nmot が0になる
        print(f"★モーター純度が古い（{d}、{age}日前）ので、純度は空欄で予想します（Kファイルが取れないため）")
        return {}
    print(f"モーター純度 {d} {len(v):,}人（{age}日前）")
    return v


# ---------------------------------------------------------------- 締切時刻
def close_times(date, jcds, deadline=None):
    """締切予定時刻。日中は変わらないので1日1回だけ取る。

    ★1場8〜10秒かかるので15場で150秒。ここだけで持ち時間を食い尽くす。
      1場取るごとに保存し、途中で打ち切っても次の回が続きから進めるようにする。
      （まとめて最後に保存する作りだと、ジョブが落ちた回はまるごと無駄になる）
    """
    path = f"{CACHE_DIR}/close_{date}.json"
    cache = _load(path, {}) or {}
    need = [j for j in jcds if str(j) not in cache]
    if need:
        print(f"締切時刻を取ります {len(need)}場", flush=True)
        for k, j in enumerate(need):
            if deadline and time.time() > deadline:
                print(f"  持ち時間が尽きたので{len(need)-k}場は次の回へ", flush=True)
                break
            times, settled = OF.fetch_close(date, j)
            if not settled:             # 通信失敗。次の回に取り直す
                print(f"  {j:02d}場 締切時刻が取れず。次の回へ", flush=True)
                continue
            cache[str(j)] = times
            _save(path, cache)          # 1場ごとに残す
            time.sleep(0.4)
    return {int(k): v for k, v in cache.items() if v}


def card(date, jcd):
    """出走表と今節成績。1日1回だけ取る"""
    path = f"{CACHE_DIR}/card_{date}_{jcd:02d}.json"
    c = _load(path)
    if c is not None:
        return c
    html = TK.fetch(TK.make_session(), jcd, date)
    if not html:
        return None
    page = TK.parse_page(html, date)
    if not page or not page.get("races") or page.get("day_no") is None:
        return None
    page["jcd"] = jcd          # parse_page は jcd を持たないので入れておく
    _save(path, page)
    return page


def official_setsu(date, jcd, rno):
    """uchisankaku が空のときの代わり。公式の出走表からそのレースの今節成績を作る（officialsetsu.py）。

    ★2026-11-19 から uchisankaku が更新されず、その日は全レース「今節成績が取れません」で見送った。
      登録番号・出走数・今節ST・日程・レース名は uchisankaku と一致、得点率は近似（ドリーム戦などでずれる）、
      順位・減点・コース別は無し。どれもモデルの重要度は小さい（今節で合わせて0.5%）。
      uchisankaku が戻れば card() がそちらを使う。
    """
    path = f"{CACHE_DIR}/os_{date}_{jcd:02d}_{rno}.json"
    c = _load(path)
    if c and c.get("races"):
        return c
    pg = OS.fetch_page(date, jcd, rno)
    if pg:
        _save(path, pg)
    return pg


TOP_N = 8          # 「出やすい順」に見せる3連単の点数

def top_combos(cp, q, odds, n=TOP_N):
    """モデルの確率が高い順に n 点。予想サイトの「3連単 出やすい順」用。

    ★買い目とは別物。買い目は q の帯と p/q で絞ったあとの残りで、
      ここは「このレースは何が出やすいと思っているか」をそのまま出す。
      当たり前の本命が並ぶことが多いが、それがモデルの素の姿。
    """
    if cp is None:
        return None
    import numpy as _np
    c = _np.asarray(cp, float)
    idx = _np.argsort(-c)[:n]
    out = []
    for i in idx:
        i = int(i)
        qi = float(q[i]) if q is not None else None
        out.append([F.COMBOS[i], round(float(c[i]), 4),
                    None if odds is None else round(float(odds[i]), 1),
                    None if not qi else round(float(c[i]) / qi, 2)])
    return out


def _lane_extra(x):
    """lanes の記録に足す項目。根拠（features.explain）と、根拠の数値に要る3つ。

    ★空や None は書かない。history.json は3分おきに commit するので膨らませない。
    """
    out = {}
    if x.get("why"):
        out["why"] = x["why"]
    for k in ("l_win", "c_win", "st_setsu"):
        if x.get(k) is not None:
            out[k] = round(float(x[k]), 2)
    return out


def site_log(date, place, jcd, rno, close, buys, cp, q, odds, wave, wind, skipped,
             lanes=None, p1=None, q1=None, nmot=None, buys_alt=None,
             rule="base", top=None, left=None):
    """index.html が読む history.json に、この回の結果を足す。

    ★1レース通知するたびに書いて commit する。まとめて最後に書くと、
      途中で落ちた回のぶんが残らない（state と同じ理由）。
    """
    h = HIO.read(SITE)
    days = h.get("days") or []
    day = next((d for d in days if d["date"] == date), None)
    if day is None:
        day = {"date": date, "picks": [], "skipped": {}}
        days.append(day)
    for k, v in (skipped or {}).items():
        day["skipped"][k] = day["skipped"].get(k, 0) + v
    if buys:
        key = f"{jcd}-{rno}"
        if not any(p["jcd"] == jcd and p["rno"] == rno for p in day["picks"]):
            day["picks"].append({
                "jcd": jcd, "place": place, "rno": rno, "close": close,
                # ★締切まで何分の時点で判定したか。窓(WIN_LO〜WIN_HI)を変えた
                #   ときに「目減りがどれだけ減ったか」を実測で比べるために残す。
                #   これが無いと窓の効果を後から測れない（2026-09-21 追加）。
                "left": None if left is None else int(left),
                "wave": None if wave is None else round(float(wave)),
                "wind": None if wind is None else round(float(wind)),
                "buys": [{"combo": F.COMBOS[i], "q": round(float(q[i]), 5),
                          "p": round(float(cp[i]), 5),
                          "pq": round(float(cp[i] / q[i]), 3),
                          "odds": round(float(odds[i]), 1)} for i in buys],
                "cost": len(buys) * BET_YEN, "nmot": nmot,
                # ★採用しなかったほうの買い目（影の記録）。実際には買っていない。
                #   rule="g" なら buys_alt は補正なしの買い目、逆も同様。
                "rule": rule, "buys_alt": buys_alt,
                # 出やすい順 TOP_N 点（買い目とは別）。[組, p, オッズ, p/q]
                "top": top,
                "combo": None, "pay": None, "hit": None, "ret": None,
                # 6艇の内訳。予想サイトで開いて中身を見るため
                "lanes": [{
                    "lane": x["lane"],
                    "name": x.get("name") or "",
                    "cls": x.get("cls_val"),
                    "n_win": x.get("n_win"),
                    "m_2ren": x.get("m_2ren"),
                    "tenji": x.get("tenji"),
                    "f": x.get("f_count"),
                    "st": x.get("avg_st"),
                    "tok": x.get("tok"),
                    "mot": (None if x.get("mot_pure") is None
                            else round(float(x["mot_pure"]), 4)),
                    "p": round(float(p1[i]), 4) if p1 is not None else None,
                    "q": round(float(q1[i]), 4) if q1 is not None else None,
                    **_lane_extra(x),
                } for i, x in enumerate(sorted(lanes or [],
                                              key=lambda z: z["lane"]))],
            })
    h["days"] = sorted(days, key=lambda d: d["date"])
    h["updated"] = datetime.now(OF.JST).isoformat(timespec="seconds")
    HIO.write(SITE, h)


def site_ana(date, place, jcd, rno, close, buy, cp, q, odds, wave, wind,
             top=None, shadow=False, left=None):
    """穴側(試験)を day["ana"] に残す。★picks には入れない。

    帯の成績と混ざると、どちらが効いているのか分からなくなる。
    集計・回収率・通知、すべて別勘定で持つ。
    """
    h = HIO.read(SITE)
    days = h.get("days") or []
    day = next((d for d in days if d["date"] == date), None)
    if day is None:
        day = {"date": date, "picks": [], "skipped": {}}
        days.append(day)
    ana = day.setdefault("ana", [])
    if any(x["jcd"] == jcd and x["rno"] == rno for x in ana):
        return
    ana.append({
        "jcd": jcd, "place": place, "rno": rno, "close": close,
        "left": None if left is None else int(left),
        "wave": None if wave is None else round(float(wave)),
        "wind": None if wind is None else round(float(wind)),
        "buys": [{"combo": F.COMBOS[i], "q": round(float(q[i]), 5),
                  "p": round(float(cp[i]), 5),
                  "pq": round(float(cp[i] / q[i]), 3),
                  "odds": round(float(odds[i]), 1)} for i in buy],
        "cost": len(buy) * BET_YEN,
        # ★そのレースの最低オッズ。§45 の足切り（8倍未満のレースだけ買う）が
        #   効いているかを、あとから記録だけで検算できるようにする
        "omin": round(float(min(odds)), 1),
        # ★シャドー（通知せず記録だけ）の印。auto_bet はこの印が付いた回を
        #   買わない。印を付けずに day["ana"] に置くと、ntfy を止めただけでは
        #   自動投票が実弾で買ってしまう（buy_ana を有効にしている場合）。
        "shadow": bool(shadow),
        "top": top,
        "combo": None, "pay": None, "hit": None, "ret": None,
    })
    h["days"] = sorted(days, key=lambda d: d["date"])
    h["updated"] = datetime.now(OF.JST).isoformat(timespec="seconds")
    HIO.write(SITE, h)


KEEP_DETAIL_DAYS = 14      # 全レースの内訳を残す日数（履歴が膨らむので）


def site_race(date, place, jcd, rno, close, status, wave, wind,
              lanes=None, p1=None, q1=None, npt=0, nmot=None, top=None,
              held=None, r1=None, left=None):
    """見たレースを全部残す（買い目が出なかったものも）。

    held: 1着の差が小さくて見送った帯の組（select_rule.MAXR1）。
          前のルールならここで買っていた。最初の回のものだけ残す。

    ★波・風で切ったレースはオッズを取っていないので、モデルの確率が無い。
      その場合は理由と気象だけ。これは仕組み上の限界で、全レースで
      モデルを回すには全レースのオッズが要り、10分に収まらない。
    """
    h = HIO.read(SITE)
    days = h.get("days") or []
    day = next((d for d in days if d["date"] == date), None)
    if day is None:
        day = {"date": date, "picks": [], "skipped": {}}
        days.append(day)
    races = day.setdefault("races", [])
    rec = {"jcd": jcd, "place": place, "rno": rno, "close": close,
           "status": status,
           # 何艇にモーター純度が付いたか。節初日は少ない。
           # ガードを外した(§23)ので、あとで「少ない回は成績が違ったか」を
           # 検算できるように残しておく
           "nmot": nmot,
           "wave": None if wave is None else round(float(wave)),
           "wind": None if wind is None else round(float(wind)),
           "npt": npt}
    if top:
        rec["top"] = top
    if r1 is not None:
        rec["r1"] = round(float(r1), 4)      # 1着の p/q の最大（MAXR1 と比べた値）
    if held:
        rec["held"] = {"buys": list(held), "left": left,
                       "r1": None if r1 is None else round(float(r1), 4)}
    if lanes and p1 is not None and q1 is not None:
        rec["lanes"] = [{
            "lane": x["lane"], "name": x.get("name") or "",
            "cls": x.get("cls_val"), "n_win": x.get("n_win"),
            "m_2ren": x.get("m_2ren"), "tenji": x.get("tenji"),
            "f": x.get("f_count"), "st": x.get("avg_st"), "tok": x.get("tok"),
            "mot": (None if x.get("mot_pure") is None
                    else round(float(x["mot_pure"]), 4)),
            "p": round(float(p1[i]), 4), "q": round(float(q1[i]), 4),
            **_lane_extra(x),
        } for i, x in enumerate(sorted(lanes, key=lambda z: z["lane"]))]
    # ★すでに「買い」や「穴のみ」で記録されているレースを、あとの周で
    #   「買い目なし」に上書きしない（2026-09-13）。
    #   穴側を通知したあと、次の周は buy_ana が空になるので、
    #   ガードが無いと「買い目なし」で塗りつぶされて記録が消える。
    RANK = {"買い": 2, "穴のみ": 1}
    old_rec = next((r for r in races
                    if r["jcd"] == jcd and r["rno"] == rno), None)
    # ★見送った帯の組は最初の回のものを残す。前のルールはそこで買って、
    #   そのレースは二度と見なかった。あとの回で上書きすると比べられない
    if old_rec is not None and old_rec.get("held"):
        rec["held"] = old_rec["held"]
    if old_rec is not None and RANK.get(old_rec.get("status"), 0) > RANK.get(status, 0):
        # 内訳と出やすい順だけ新しいものに差し替えて、状態(と点数)は残す
        # ★ここで return してはいけない。下の保存まで進めないと書かれない
        if lanes and p1 is not None and q1 is not None:
            old_rec["lanes"] = rec["lanes"]
        if top:
            old_rec["top"] = top
        if nmot is not None:      # ★None で上書きすると §23 の検算材料が消える
            old_rec["nmot"] = nmot
        if "r1" in rec:
            old_rec["r1"] = rec["r1"]
        if rec.get("held"):
            old_rec["held"] = rec["held"]
    else:
        races[:] = [r for r in races
                    if not (r["jcd"] == jcd and r["rno"] == rno)]
        races.append(rec)
    races.sort(key=lambda r: (r.get("close") or "", r["jcd"]))

    # 古い日の内訳は落とす（履歴が膨らむ）
    keep = sorted({d["date"] for d in days})[-KEEP_DETAIL_DAYS:]
    for d in days:
        if d["date"] not in keep:
            for r in d.get("races") or []:
                r.pop("lanes", None)

    h["days"] = sorted(days, key=lambda d: d["date"])
    h["updated"] = datetime.now(OF.JST).isoformat(timespec="seconds")
    HIO.write(SITE, h)


def site_run(date):
    """この回が動いたことを history.json に残す（心拍）。

    ★対象レースが無い回は何も書かずに戻っていたので、
      「動いていない」のか「動いたが対象が無かった」のか区別できなかった。
      daily.py の誤報の原因。
    """
    h = HIO.read(SITE)
    days = h.get("days") or []
    day = next((d for d in days if d["date"] == date), None)
    if day is None:
        day = {"date": date, "picks": [], "skipped": {}}
        days.append(day)
    day["runs"] = day.get("runs", 0) + 1
    day["last_run"] = datetime.now(OF.JST).strftime("%H:%M")
    h["days"] = sorted(days, key=lambda d: d["date"])
    h["updated"] = datetime.now(OF.JST).isoformat(timespec="seconds")
    HIO.write(SITE, h)


def racecard(date, jcd, rno, official=True):
    """出走表。1レース1回だけ取り、cache に残す。

    ★info.kyotei.fun は GitHub Actions から時々まったく届かない（実測。
      同じコードで通る回と ConnectTimeout で全滅する回がある）。
      締切4〜30分前という短い窓でそれに当たると、そのレースは落とすしかない。
      prefetch.py で朝のうちに全レースぶん取って cache に入れておけば、
      本番の窓では取りに行かなくて済む。

      出走表の数値（勝率・モーター2連率など）は日中変わらないので、
      朝の値をそのまま使ってよい。展示タイムだけは朝には無いが、
      それは直前情報から補う（main を参照）。
    """
    global _KF_DOWN
    path = f"{CACHE_DIR}/rc_{date}_{jcd:02d}_{rno}.json"
    c = _load(path)
    if c and len(c) == 6:
        return c
    rc = None if _KF_DOWN else RC.fetch_racecard(date, jcd, rno)
    if rc and len(rc) == 6:
        _save(path, rc)
        return rc
    # ★取れなければ公式（boatrace.jp）の出走表で代える（2026-11-04）。
    #   info.kyotei.fun は GitHub Actions からまったく届かない日がある（11/4 は全滅）。
    #   公式は 級別・年齢・平均ST・全国・モーター・ボートが info.kyotei.fun と一致し、
    #   体重・F数・当地勝率・当地2連率の4つだけ定義が違う（cardcheck.py、2026-08-22）。
    #   4つを入れ替えても 3連単の確率のずれは中央値0.0009、帯の買い目は
    #   99レース中88レースで同じ（2026年10月、1,790レース）。レースを丸ごと
    #   落とすよりずっとよいので、届かないときだけ使う。
    #   1回届かなければ、この回のあいだは info.kyotei.fun を飛ばす（1件25秒待つため）
    _KF_DOWN = True
    if not official:          # prefetch は info.kyotei.fun のぶんだけ先取りする
        return rc
    oc = OC.fetch_card(date, jcd, rno)
    if oc and len(oc) == 6 and all(x.get("n_win") is not None for x in oc):
        for x in oc:
            x["src"] = "official"
        print(f"    公式の出走表で代えました（{jcd:02d}場 {rno}R）")
        _save(path, oc)
        return oc
    return rc


_KF_DOWN = False       # この回のあいだ info.kyotei.fun が届かないと分かったら True


def build_lanes(rc, page, jcd, rno, motor):
    """1レース6艇ぶんの特徴量入力を作る。

    出走表の数値(CARD)は info.kyotei.fun から   ← 学習データ raw/ と同じ取得元
    今節成績(SETSU)と登録番号は uchisankaku から ← 学習データ tokuten/ と同じ取得元
    この分担を崩すと、学習と本番で特徴量の中身が変わる(v23 の不具合)。
    """
    tkr = None
    for r in page["races"]:
        if r["rno"] == rno:
            tkr = r
            break
    if tkr is None or len(rc) != 6:
        return None
    tk = {x["lane"]: x for x in tkr["lanes"]}
    out = []
    for e in sorted(rc, key=lambda z: z["lane"]):
        x = tk.get(e["lane"], {})
        out.append({
            # --- 出走表 (info.kyotei.fun) ---
            "lane": e["lane"], "cls_val": e.get("cls_val"), "age": e.get("age"),
            "weight": e.get("weight"), "f_count": e.get("f_count"),
            "avg_st": e.get("avg_st"), "n_win": e.get("n_win"),
            "n_2ren": e.get("n_2ren"), "l_win": e.get("l_win"),
            "l_2ren": e.get("l_2ren"), "m_2ren": e.get("m_2ren"),
            "b_2ren": e.get("b_2ren"),
            "tenji": e.get("tenji") if e.get("tenji") else None,
            # --- 今節成績 (uchisankaku) ---
            "tok": x.get("tokuten"), "srank": x.get("rank"),
            "genten": x.get("genten"), "nruns": x.get("n_runs"),
            "st_setsu": x.get("st_setsu"), "c_win": x.get("c_win"),
            "c_ren3": x.get("c_ren3"), "c_st": x.get("c_st"),
            "toban": x.get("toban"), "name": x.get("name") or e.get("name"),
            # --- Kファイル (motor.py) ---
            "mot_pure": motor.get(str(x.get("toban"))),
        })
    if len(out) != 6:
        return None
    meta = {"jcd": jcd, "rno": rno,
            "day_no": page.get("day_no"), "n_days": page.get("n_days"),
            "is_final": 1 if any(w in (tkr.get("name") or "")
                                 for w in ("準優", "優勝", "選抜")) else 0}
    return out, meta


# ---------------------------------------------------------------- 通知
def notify_ana(topic, jcd, rno, net, buy, cp, q, odds, wave, wind):
    """穴側(試験)の通知。★実弾を入れるかはレースごとに自分で決めること。

    帯の買い目とは別の通知にする。混ぜると、あとで収支を分けられなくなる。
    """
    if not topic:
        print("    (ntfy トピック未設定なので通知しません)")
        return False
    import requests
    lines = [f"{F.COMBOS[i]}  {odds[i]:.1f}倍  p/q {cp[i]/q[i]:.2f}" for i in buy]
    body = ("\n".join(lines) +
            f"\n{len(buy)}点 × {BET_YEN}円 = {len(buy)*BET_YEN:,}円"
            f"\n波{wave:.0f}cm 風{wind:.0f}m"
            "\n★試験運用。帯の買い目とは別勘定です"
            "\n検証 回収率153.6%(確定オッズ・的中73本)")
    payload = {"topic": topic,
               "title": f"穴側(試験) {VENUE.get(jcd, jcd)} {rno}R  ネット{net}締切",
               # ★優先度は帯と同じ4(高)。3(既定)だと端末によっては
               #   音も振動も出ず、締切までに気づけない（2026-09-13）。
               #   見分けは題の「穴側(試験)」と🧪の印で付ける。
               "message": body, "priority": 4, "tags": ["test_tube"]}
    try:
        r = requests.post("https://ntfy.sh", json=payload, timeout=15)
        if r.status_code >= 300:
            print(f"    ntfy応答 {r.status_code}: {r.text[:120]}")
        return r.status_code < 300
    except requests.RequestException as e:
        print(f"    通知できませんでした: {type(e).__name__}")
        return False


def notify(topic, jcd, rno, net, buy, cp, q, wave, wind):
    if not topic:
        print("    (ntfy トピック未設定なので通知しません)")
        return False
    import requests
    lines = [f"{F.COMBOS[i]}  {1.0/q[i]*0.748:.0f}倍相当  p/q {cp[i]/q[i]:.2f}"
             for i in buy]
    body = ("\n".join(lines) +
            f"\n{len(buy)}点 × {BET_YEN}円 = {len(buy)*BET_YEN:,}円"
            f"\n波{wave:.0f}cm 風{wind:.0f}m"
            "\n実測 回収率96%(確定オッズでの検証値。実運用は下がります)")
    payload = {"topic": topic,
               "title": f"勝負 {VENUE.get(jcd, jcd)} {rno}R  ネット{net}締切",
               "message": body, "priority": 4, "tags": ["fire"]}
    try:
        r = requests.post("https://ntfy.sh", json=payload, timeout=15)
        if r.status_code >= 300:
            print(f"    ntfy応答 {r.status_code}: {r.text[:120]}")
        return r.status_code < 300
    except Exception as e:
        print(f"    ntfy失敗 {type(e).__name__}")
        return False


# ---------------------------------------------------------------- 本体
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="YYYYMMDD。省略すると今日")
    ap.add_argument("--dry", action="store_true", help="通知せず結果だけ出す")
    ap.add_argument("--win", default=None,
                    help="動作確認用。締切まで何分〜何分を対象にするか 例 4,600")
    ap.add_argument("--budget", type=int, default=200,
                    help="この秒数を過ぎたら新しいレースに着手しない")
    # ★2着の補正（メモ §34）。モデルがあれば既定で使う。
    #   期待値では上（+2.3pt）だが確かではない（75%）。紙で回している間は
    #   期待値に従う。使わないほうも毎回記録するので、比較は続けられる。
    ap.add_argument("--no-ana", dest="ana", action="store_false", default=True,
                    help="穴側(試験)を計算しない")
    # ★穴側は既定でシャドー（記録だけ残して通知しない）。独立期間で87.5%、
    #   事前登録の判定は「再現せず」だった（ana_howto.md）。しきい値を 1.15 に
    #   上げても独立期間はトントンまでしか戻らないので、実弾の通知は出さない。
    ap.add_argument("--ana-notify", dest="ana_notify", action="store_true",
                    default=False, help="穴側(試験)を通知する（既定は記録のみ）")
    ap.add_argument("--no-g", dest="use_g", action="store_false", default=True,
                    help="2着の補正を使わない（従来の作り方に戻す）")
    args = ap.parse_args()
    t0 = time.time()
    win_lo, win_hi = WIN_LO, WIN_HI
    if args.win:
        win_lo, win_hi = (int(x) for x in args.win.split(","))
        print(f"★動作確認モード 締切{win_lo}〜{win_hi}分前を対象にします")

    now = datetime.now(OF.JST)
    date = args.date or now.strftime("%Y%m%d")
    topic = os.environ.get("NTFY_TOPIC", "")
    # ★prune は当日の通常実行のときだけ。--dry や --date で過去日を指定した回に
    #   走らせると、その日以外＝**今日の** notified_*.json まで消えてしまい、
    #   次の本番実行で通知済みのレースを二重に通知する。
    if not args.dry and date == now.strftime("%Y%m%d"):
        prune(date)
    model, model_feats = load_model()
    # ★2着の補正（メモ §30）。model/lgb_2nd.txt が無ければ None で、
    #   そのとき g=1 となり従来とまったく同じ動きになる。
    m2 = SEC.load(MODEL_DIR)
    m3 = THI.load(MODEL_DIR)
    if not args.use_g:
        m2 = m3 = None
    print("2着の補正 " + ("使う" if m2 is not None else "なし") +
          " / 3着の補正 " + ("使う" if m3 is not None else "なし"))
    # ★--no-g は「従来の作り方(補正なし)に戻す」ための明示の指定。そのときだけ
    #   補正なしで買ってよい。指定していないのに補正が無いのは配置の事故なので、
    #   帯は買わずに知らせる（黙って負けるしきい値で買うほうが危ない）。
    base_ok = not args.use_g
    if args.use_g and m2 is None:
        print("★2着の補正(g)が読めません。帯は買いません。"
              "h だけ／補正なしでは、両期間そろって100%を超えるしきい値が"
              "ありません（band_howto.md §12）")
    # ★穴側(試験)は g と h の両方が要る。片方でも無ければ回らない（メモ §41）
    ana_on = bool(args.ana and m2 is not None and m3 is not None)
    ana_shadow = ana_on and not args.ana_notify
    print("穴側(試験) " + ("なし" if not ana_on else
                        "記録のみ(シャドー)" if ana_shadow else "通知あり")
          + f" / p/q>{SR.ANA_PQ_MIN}")
    motor = load_motor()

    st_path = f"{STATE_DIR}/notified_{date}.json"
    # --dry では通知済みを見ない(同じ日に何度でも同じ結果が出せるように)
    done = set() if args.dry else set(_load(st_path, []) or [])

    if not args.dry:
        site_run(date)          # ここまで来たら「動いた」と記録する

    # 1. 淡水は最初から見ない
    targets = [j for j in VENUE if j not in SR.TANSUI]
    print(f"対象の場 {len(targets)}場 (淡水{len(SR.TANSUI)}場は除外)")

    # 2. 締切まで WIN_LO〜WIN_HI 分のレースを拾う
    sched = close_times(date, targets, deadline=t0 + args.budget * 0.6)
    todo = []
    snap_only = []      # 買い終えたレース。オッズを記録するだけ（下の ★記録だけ）
    for jcd, times in sched.items():
        for rno, hhmm in enumerate(times, start=1):
            net = OF.net_close(hhmm)
            left = OF.mins_left(net, now)
            key = f"{jcd}-{rno}"
            # ★穴側を使うときは、帯と穴側の両方が済むまで対象に残す。
            #   帯だけで落とすと、帯が先に成立したレースの穴側が
            #   （通知に失敗した場合も、あとで窓に入った場合も）二度と拾えず、
            #   穴側の記録が「帯も出たレース」に偏って欠ける。
            fin = key in done and (not ana_on or f"{key}a" in done)
            if left is None or not (win_lo <= left <= win_hi):
                continue
            if fin:
                snap_only.append((jcd, rno, net))
                continue
            todo.append((jcd, rno, net, left))
    todo.sort(key=lambda z: z[3])
    print(f"締切{win_lo}〜{win_hi}分前のレース {len(todo)}件"
          + (f"  (通知済み {len(done)}件)" if done else "")
          + (f"  記録だけ {len(snap_only)}件" if snap_only else ""))
    if not todo and not snap_only:
        return

    bought = bought_ana = 0
    skips = {}          # 見送りの内訳（サイトに出す）

    def skip(reason):
        skips[reason] = skips.get(reason, 0) + 1

    seen_x = []         # この回に見たレース。最後に他の賭式のオッズを記録する
    for k, (jcd, rno, net, left) in enumerate(todo):
        # ★持ち時間を超えたら打ち切る。GitHub Actions のジョブ上限に当たると
        #   通知済みの記録も残らないまま丸ごと捨てられる（実測で経験）。
        if time.time() - t0 > args.budget:
            print(f"  持ち時間{args.budget}秒を超えたので"
                  f"残り{len(todo)-k}件は次の回へ")
            break
        left = OF.mins_left(net, datetime.now(OF.JST))   # 時計を取り直す
        if left is None or left < win_lo:
            print(f"  {VENUE.get(jcd, jcd)} {rno}R 締切に間に合わないので見送り")
            continue
        tag = f"{VENUE.get(jcd, jcd)} {rno}R (あと{left}分)"
        # 3. 直前情報 → 波・風で足切り
        info = BI.fetch(date, jcd, rno)
        wave, wind = BI.wave_wind(info)
        # ★帯は淡水を外すだけ（2026-09-20、band_howto.md §14）。
        #   波・風の大きさでは切らない。値が取れないレースは、波高・風速が
        #   モデルの特徴量でもあるので従来どおり見送る。
        if not SR.band_ok(jcd, wave, wind):
            print(f"  {tag} 見送り  波{wave} 風{wind}")
            skip("淡水" if int(jcd) in SR.TANSUI else "データ欠")
            if not args.dry:
                site_race(date, VENUE.get(jcd, str(jcd)), jcd, rno, net,
                          "淡水" if int(jcd) in SR.TANSUI else "気象が取れない",
                          wave, wind)
            continue
        pg = card(date, jcd)
        if not pg:
            pg = official_setsu(date, jcd, rno)
            if pg:
                print(f"  {tag} 今節成績は公式の出走表で代えました（uchisankaku が空）")
        if not pg:
            print(f"  {tag} 今節成績が取れません")
            skip("データ欠")
            if not args.dry:
                site_race(date, VENUE.get(jcd, str(jcd)), jcd, rno, net, "今節成績が取れません", wave, wind)
            continue
        rc = racecard(date, jcd, rno)
        if not rc:
            print(f"  {tag} 出走表が取れません")
            skip("データ欠")
            if not args.dry:
                site_race(date, VENUE.get(jcd, str(jcd)), jcd, rno, net, "出走表が取れません", wave, wind)
            continue
        got = build_lanes(rc, pg, jcd, rno, motor)
        if not got:
            print(f"  {tag} 出走表の形が違います")
            skip("データ欠")
            if not args.dry:
                site_race(date, VENUE.get(jcd, str(jcd)), jcd, rno, net, "出走表の形が違います", wave, wind)
            continue
        lanes, meta = got
        # ★水面気象をモデルに渡す（2026-09-23 追加）。
        #   古いモデルは features.json にこれらが無いので受け取らない。
        #   wind_w は直前情報の is-wind<N> そのもの（水面基準）。
        meta["wave"], meta["wind"] = wave, wind
        meta["wind_w"] = BI.wind_w(info)
        # 展示タイムは出走表側を優先し、無ければ直前情報で補う
        for x in lanes:
            if not x.get("tenji"):
                x["tenji"] = (info.get("tenji") or {}).get(x["lane"])
        if sum(1 for x in lanes if x.get("tenji")) < 6:
            print(f"  {tag} 展示タイムがまだ出ていません")
            skip("データ欠")
            if not args.dry:
                site_race(date, VENUE.get(jcd, str(jcd)), jcd, rno, net, "展示タイムがまだ出ていません", wave, wind)
            continue
        # ★「純度が3艇未満なら見送り」を外した（2026-09-04、メモ §23）。
        #   このガードは select_rule.py に無い。つまり95.3%のバックテストは
        #   節初日のレースも買っていた。本番だけが違う母集団を買っていた。
        #   捨てていたレースを測ると 回収率95.7% / 実測/市場 1.290 で遜色なし。
        #   買い目の12%を理由なく捨てていたことになる。
        #   壊れ検知は load_motor（空・3日以上古い）と motor.yml（500人未満で失敗）
        #   の二段で足りている。個別レースのガードは節初日を弾いていただけ。
        nmot = sum(1 for x in lanes if x.get("mot_pure") is not None)
        if not args.dry:
            snap_inputs(date, jcd, rno, lanes, meta)        # late.py が締切直前に同じ判定をするため
        # 4. オッズ
        if time.time() - t0 > args.budget + 60:
            print(f"  {tag} 持ち時間を大きく超えたので中止")
            break
        odds = OF.fetch_odds(date, jcd, rno)
        if odds and not args.dry:
            snap_odds(date, jcd, rno, left, odds)
            seen_x.append((jcd, rno, net))
        q, q1 = F.market_probs(odds) if odds else (None, None)
        if q is None:
            print(f"  {tag} オッズが取れません")
            skip("データ欠")
            if not args.dry:
                site_race(date, VENUE.get(jcd, str(jcd)), jcd, rno, net, "オッズが取れません",
                          wave, wind, nmot=nmot)
            continue
        X = F.build_race(lanes, meta, q1, feats=model_feats)
        raw = np.asarray(model.predict(X), dtype=float)
        p1 = raw / raw.sum()
        # ★予想サイトの「根拠」。市場と枠番を除いた要因の寄与の上位3つ。
        #   記録だけなので、失敗しても予想は止めない
        try:
            why = F.explain(model.predict(X, pred_contrib=True), model_feats)
        except Exception as e:          # noqa: BLE001
            print(f"  (根拠を作れず: {type(e).__name__})")
            why = [""] * len(lanes)
        for x, w in zip(lanes, why):
            x["why"] = w
        cp = F.trifecta(p1, q)
        # ★2着の補正 g（メモ §30-33）。既定では「影で計算して記録するだけ」で、
        #   実際に買う中身は変えない。bt.py の結果が前半後半で割れたため、
        #   採否は前向きの記録で決める。--use-g を付けたときだけ実際に使う。
        # ★採用したほうを buy に、採用しなかったほうを buy_alt に。
        #   どちらも毎回計算して記録する。あとから比べられるようにするため。
        buy_base = SR.pick(q, cp)
        buy_alt = None
        # ★どの補正が揃っているかでしきい値が変わる（band_howto.md §12）。
        #   g+h    → PQ_MIN_GH (1.15)
        #   g だけ → PQ_MIN_G  (1.11)
        #   h だけ → **買わない**。両期間そろって100%を超えるしきい値が無い。
        #   ★前は「h があれば PQ_MIN_GH」と書いていたため、g が欠けて h だけ
        #     残った場合に、検証していない組み合わせを g+h 用のしきい値で
        #     買ってしまう形になっていた（2026-09-20 修正）。
        th = (SR.PQ_MIN_GH if (m2 is not None and m3 is not None)
              else SR.PQ_MIN_G if m2 is not None else None)
        if th is not None:
            mt = dict(meta, wave=wave, wind=wind)
            qa = np.asarray(q, float)
            g = SEC.gmatrix(m2, lanes, mt, qa, F.FIRST, SEC_IDX)
            cpg = cp * g[F.FIRST, SEC_IDX]
            if m3 is not None:
                cpg = cpg * THI.hvector(m3, lanes, mt, qa,
                                        F.FIRST, SEC_IDX, THI_IDX)
            cpg = cpg / cpg.sum()
            cp, buy, buy_alt = cpg, SR.pick(q, cpg, th), buy_base
        elif base_ok:
            buy = buy_base           # --no-g で明示的に従来の作り方にしたとき
        else:
            buy = []                 # 補正が壊れている。黙って劣化させない
        # ★穴側(試験)。メモ §41。帯とは別勘定で持つ。
        #   g と h の両方が入っているときだけ。検証がその形でしか無いので、
        #   片方でも欠けたら回さない。
        #   ★通知済みの管理は帯と別のキー("<jcd>-<rno>a")で持つ。
        #     同じキーにすると「穴側が先に出た → レースごと done → そのあと
        #     帯が条件を満たしても買えない」ことが起きる。帯のほうが本命なので、
        #     試験ルールに先を越されてはいけない。
        if f"{jcd}-{rno}" in done:
            buy, buy_alt = [], None      # 帯はもう通知済み。二重に出さない
        # ★1着の差が小さいレースは帯を見送る（select_rule.MAXR1、band_howto.md §27）。
        #   見送った組は held に残す（前のルールなら何を買っていたか。あとで比べる）。
        #   done には入れない。次の回で 1着の差が開けば、そこで買う
        #   （bt_snap.py の「p/q最大の足切り」と同じ作り）。
        r1_pass, r1 = SR.r1_ok(p1, q1)
        held = []
        if buy and not r1_pass:
            held, buy = buy, []
        buy_ana = []
        # ★穴側は従来の足切り(ana_ok)のまま。帯が波・風を外したあとも、
        #   登録した母集団を変えない（ana_howto.md §8 の事前登録）。
        if (ana_on and f"{jcd}-{rno}a" not in done
                and SR.ana_ok(jcd, wave, wind)):
            # ★見送った帯の組も除く。穴側の母集団を足切りで変えないため
            picked = set(buy) | set(held)
            buy_ana = [i for i in SR.pick_ana(q, cp, odds) if i not in picked]
        if not buy and f"{jcd}-{rno}" not in done:
            # ★帯の見送り内訳は、穴側が出たかどうかと関係なく数える。
            #   ここを穴側とまとめると、帯の「見送り」の数字が試験ルールで動く
            # ★補正モデルが読めなくて見送った回を「帯の外」に混ぜない。
            #   混ぜると、モデルが丸ごと落ちた日が「買い目が出なかった普通の日」
            #   に見えてしまい、気づけない。
            skip("補正モデルが読めない" if (th is None and not base_ok)
                 else "1着の差が小さい" if held
                 else "帯の外／p/q不足")
        held_c = [F.COMBOS[i] for i in held] or None
        if held:
            print(f"  {tag} 帯を見送り(1着の差が小さい p/q最大 {r1:.3f} < {SR.MAXR1})  "
                  + " ".join(held_c) + f"  波{wave:.0f}cm 風{wind:.0f}m")
        if not buy and not buy_ana:
            if f"{jcd}-{rno}" in done:
                print(f"  {tag} 穴側も出ず(帯は通知済み)  波{wave:.0f}cm 風{wind:.0f}m")
            elif not held:
                print(f"  {tag} 買い目なし  波{wave:.0f}cm 風{wind:.0f}m")
            if not args.dry:
                site_race(date, VENUE.get(jcd, str(jcd)), jcd, rno, net, "買い目なし",
                          wave, wind, lanes, p1, q1, nmot=nmot,
                          top=top_combos(cp, q, odds),
                          held=held_c, r1=r1, left=left)
            continue
        if buy:
            print(f"  {tag} ★{len(buy)}点  波{wave:.0f}cm 風{wind:.0f}m  "
                  + " ".join(f"{F.COMBOS[i]}(p/q {cp[i]/q[i]:.2f})" for i in buy))
        if buy_ana:
            print(f"  {tag} 穴{len(buy_ana)}点(試験"
                  + ("・シャドー" if ana_shadow else "") + ")  "
                  + " ".join(f"{F.COMBOS[i]}({odds[i]:.1f}倍 p/q {cp[i]/q[i]:.2f})"
                             for i in buy_ana))
        if args.dry:
            continue
        # ★片方の通知が失敗しても、成功したほうは done に入れる。
        #   まとめて判定すると、失敗した側のせいで成功した側まで
        #   次の周に二重通知される。
        ok = bool(buy) and notify(topic, jcd, rno, net, buy, cp, q, wave, wind)
        # ★シャドーのときは通知を出さず、記録だけ残す。done にも入れるので
        #   同じレースを次の周でまた記録することはない。
        if not buy_ana:
            ok_ana = False
        elif ana_shadow:
            ok_ana = True
        else:
            ok_ana = notify_ana(topic, jcd, rno, net, buy_ana,
                                cp, q, odds, wave, wind)
        if ok or ok_ana:
            # ★通知した事実を真っ先に残す。site_* が落ちたときに
            #   「通知は出たのに done に無い」状態になると二重通知になる
            if ok:
                done.add(f"{jcd}-{rno}")
            if ok_ana:
                done.add(f"{jcd}-{rno}a")
            _save(st_path, sorted(done))
            tops = top_combos(cp, q, odds)
            if ok:
                site_log(date, VENUE.get(jcd, str(jcd)), jcd, rno, net,
                         buy, cp, q, odds, wave, wind, None,
                         lanes=lanes, p1=p1, q1=q1, nmot=nmot,
                         buys_alt=(None if buy_alt is None
                                   else [F.COMBOS[i] for i in buy_alt]),
                         rule=("g+h" if (m2 is not None and m3 is not None)
                               else "g" if m2 is not None else "base"),
                         top=tops, left=left)
                bought += 1
            if ok_ana:
                site_ana(date, VENUE.get(jcd, str(jcd)), jcd, rno, net,
                         buy_ana, cp, q, odds, wave, wind, top=tops,
                         shadow=ana_shadow, left=left)
                bought_ana += 1
            site_race(date, VENUE.get(jcd, str(jcd)), jcd, rno, net,
                      "買い" if ok else "穴のみ",
                      wave, wind, lanes, p1, q1, npt=len(buy) if ok else 0,
                      nmot=nmot, top=tops, held=held_c, r1=r1, left=left)
    # ★記録だけ：買い終えたレースも、締切までオッズを残す（band_howto.md §22）。
    #   買ったら二度と見ない作りだと、「締切に近い回だけで判定したら」を
    #   公平に比べられない（早く買えたレースの遅い回が抜けて偏る）。
    #   判定も通知もしない。持ち時間を大きく超えたらやめる。
    if not args.dry:
        for jcd, rno, net in snap_only:
            if time.time() - t0 > args.budget + 60:
                print(f"  持ち時間を超えたので記録だけの残り{len(snap_only)}件は次の回へ")
                break
            left = OF.mins_left(net, datetime.now(OF.JST))
            if left is None or left < win_lo:
                continue
            odds = OF.fetch_odds(date, jcd, rno, verbose=False)
            if odds:
                snap_odds(date, jcd, rno, left, odds, done=True)
    # ★記録だけ：見たレースの単勝・複勝・2連単・2連複の判定時オッズ（band_howto.md §30）。
    #   判定と通知が終わってから取るので、買い目は遅れない。後から取り直せない値。
    #   3連複・拡連複と確定オッズは、翌朝 collect_odds.py が取る
    #   ★持ち時間より早めに切る。PC は3分おきなので、1回が長引くと次の回が飛ぶ
    if not args.dry:
        for jcd, rno, net in seen_x:
            if time.time() - t0 > args.budget - 30:
                break
            left = OF.mins_left(net, datetime.now(OF.JST))
            if left is None or left < 1:
                continue
            x = OX.fetch(date, jcd, rno, pages=("oddstf", "odds2tf"))
            if x:
                snap_x(date, jcd, rno, left, x)
    if not args.dry and skips:
        site_log(date, None, None, None, None, None, None, None, None,
                 None, None, skips)
    print(f"通知 {bought}件"
          + (f"  穴側(試験) {bought_ana}件"
             + ("（シャドー。通知していません）" if ana_shadow else "")
             if bought_ana else ""))


if __name__ == "__main__":
    main()
