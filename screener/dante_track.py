"""추천 성과 추적 (2026-12-10 justin 요청).

알림에 낸 종목을 알림의 진입가에 샀다고 가정하고 1·2·3거래일 뒤 결과를 채점한다.
  손절  이후 봉 저가가 손절가 이하 → 손절가에 청산 (시가가 이미 아래면 시가). 같은 날 익절가도 닿았으면 손절로 본다(보수적).
  익절  고가가 익절가 이상 → 익절가에 청산 (시가가 이미 위면 시가)
  나머지는 N번째 거래일 종가. '상승' = 3거래일 뒤(청산 포함) 수익률 > 0.
  진입가는 알림의 진입가(아침=전일 종가, 오후 장중=14시대 장중가). 진입 당일 남은 장(오후 알림 뒤 ~15:30)은 채점하지 않는다.

기록  reports/dante/track.json    실제 알림에 나간 종목과 채점 결과
소급  reports/dante/backfill.json  최근 N거래일 전 종목에서 기법·바닥 반등이 성립한 모든 봉을 같은 규칙으로 채점한 것
반영  기법·조건 묶음별 3일 상승 비율을 표본 수로 수축(사전 20건)해 평균과의 차이만큼 순위 점수에 더하고,
      표본 30건 이상에서 평균보다 12%p 넘게 낮고 평균 수익률이 마이너스인 묶음에 걸린 종목은 추천에서 뺀다.
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import FinanceDataReader as fdr
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
TRACK = ROOT / "reports" / "dante" / "track.json"
BACKFILL = ROOT / "reports" / "dante" / "backfill.json"
H = 3            # 채점 거래일 수
PRIOR = 20       # 수축 사전 표본 수
MIN_N = 30       # 제외 판단 최소 표본
GAP = 0.12       # 평균보다 이만큼 낮으면 제외 후보
ADJ_K = 10       # 상승 비율 1%p 차이 = 0.1점
ADJ_MAX = 3


def kind_of(h):
    return [s[0] for s in h["sig"]] if h.get("sig") else ["바닥 반등"]


def rsi_val(h):
    txt = h.get("rsi") or (h.get("rebound") or {}).get("rsi") or ""
    m = re.search(r"RSI (\d+)", txt)
    return int(m.group(1)) if m else None


def feat_of(h):
    """조건 묶음용 값. 예전 알림에 없던 값은 넣지 않는다(그 묶음 집계에서 빠진다)."""
    f = {"vol_x": h.get("vol_x", 0), "chg": h.get("chg", 0), "rsi": rsi_val(h)}
    for src, dst in [("gc5_20", "gc"), ("from_bottom", "from_bottom"), ("val_x", "val_x"), ("vol_score", "vol_score")]:
        if src in h:
            f[dst] = h[src]
    return f


def stop_target(h):
    """알림 상자의 손절·익절. 예전 알림(plan 없음)은 실패 기준에서 손절을 읽고 익절은 손익비 2:1."""
    p = h.get("plan")
    if p:
        return p["entry"], p["stop"], p["target"]
    e = float(h["close"])
    fails = [s[2] for s in h.get("sig") or []] or [(h.get("rebound") or {}).get("fail", "")]
    lv = []
    for f in fails:
        nums = re.findall(r"\d[\d,]*", f or "")
        if nums and float(nums[-1].replace(",", "")) < e:
            lv.append(float(nums[-1].replace(",", "")))
    stop = max(lv) if lv else e * 0.95
    return int(e), int(stop), int(e + 2 * (e - stop))


def grade(fut, entry, stop, target):
    """fut: 신호 다음 거래일부터의 일봉(최대 H개). {"1": {"d", "ret", "exit"}, ...}"""
    res, ex = {}, None
    for k, (d, b) in enumerate(fut.iloc[:H].iterrows(), 1):
        if ex is None:
            if b["Low"] <= stop:
                ex = ("손절", min(stop, b["Open"]))
            elif b["High"] >= target:
                ex = ("익절", max(target, b["Open"]))
        price = ex[1] if ex else b["Close"]
        res[str(k)] = {"d": str(d.date()), "ret": round((float(price) / entry - 1) * 100, 2), "exit": ex[0] if ex else ""}
    return res


def keys(rec):
    f = rec["feat"]
    ks = [f"기법 {n}" for n in rec["kind"]]
    if "gc" in f:
        gc = f["gc"]
        ks.append("5/20 GC " + ("3봉 안" if gc is not None and gc <= 3 else "4~9봉 전" if gc is not None else "없음"))
    if "from_bottom" in f:
        fb = f["from_bottom"]
        ks.append("바닥 대비 " + ("+20% 이하" if fb <= 20 else "+20~35%" if fb <= 35 else "+35~50%" if fb <= 50 else "+50% 초과"))
    r = f.get("rsi")
    if r is not None:
        ks.append("RSI " + ("75 이상" if r >= 75 else "60~74" if r >= 60 else "59 이하"))
    vx = f.get("vol_x", 0)
    ks.append("거래량 " + ("10배 이상" if vx >= 10 else "2~10배" if vx >= 2 else "2배 미만"))
    c = f.get("chg", 0)
    ks.append("당일 " + ("+15% 이상" if c >= 15 else "+5~15%" if c >= 5 else "+5% 미만"))
    if "val_x" in f:
        ks.append("거래대금 전일 " + ("5배 이상" if f["val_x"] >= 5 else "5배 미만"))
    return ks


def done(rec):
    return str(H) in (rec.get("res") or {})


def stats(recs):
    recs = [r for r in recs if done(r)]
    if not recs:
        return {"n": 0, "base": 0.5, "keys": {}}
    up = lambda r: r["res"][str(H)]["ret"] > 0
    base = sum(map(up, recs)) / len(recs)
    acc = {}
    for r in recs:
        for k in keys(r):
            a = acc.setdefault(k, [0, 0, 0.0, 0])
            a[0] += 1
            a[1] += up(r)
            a[2] += r["res"][str(H)]["ret"]
            a[3] += r["res"][str(H)]["exit"] == "손절"
    ks = {}
    for k, (n, u, s, st) in acc.items():
        ks[k] = {"n": n, "rate": round(u / n, 3), "avg": round(s / n, 2), "stop": round(st / n, 3),
                 "shrunk": round((u + PRIOR * base) / (n + PRIOR), 3)}
    return {"n": len(recs), "base": round(base, 3), "avg": round(sum(r["res"][str(H)]["ret"] for r in recs) / len(recs), 2), "keys": ks}


def bad_keys(st):
    return {k for k, v in st["keys"].items() if v["n"] >= MIN_N and v["rate"] <= st["base"] - GAP and v["avg"] < 0}


def annotate(h, st, bad):
    """h 에 perf(순위 가감점), perf_bad(걸린 성적 미달 묶음), perf_note(한 줄) 를 붙인다."""
    rec = {"kind": kind_of(h), "feat": feat_of(h)}
    ks = [k for k in keys(rec) if k in st["keys"]]
    adj = sum(st["keys"][k]["shrunk"] - st["base"] for k in ks) * ADJ_K
    h["perf"] = round(max(-ADJ_MAX, min(ADJ_MAX, adj)), 2)
    h["perf_bad"] = [k for k in ks if k in bad]
    p = max(0.05, min(0.95, st["base"] + sum(st["keys"][k]["shrunk"] - st["base"] for k in ks)))
    tech = [f"{k[3:]} {st['keys'][k]['rate'] * 100:.0f}%({st['keys'][k]['n']}건)" for k in ks if k.startswith("기법 ")]
    h["perf_p"] = round(p, 3)
    if st["n"]:
        h["perf_note"] = (f"과거 성적: 같은 기법 3거래일 뒤 상승 {', '.join(tech) or '표본 없음'}, 조건까지 반영 {p * 100:.0f}%"
                          + (f" ⚠ 성적 미달 조건: {', '.join(h['perf_bad'])}" if h["perf_bad"] else ""))


# ---------- 실제 알림 기록 ----------

def load_track():
    if TRACK.exists():
        return json.loads(TRACK.read_text(encoding="utf-8"))
    return {"picks": []}


def save_track(t):
    TRACK.write_text(json.dumps(t, ensure_ascii=False, indent=0), encoding="utf-8")


def record(t, shown, asof, mode, intraday, generated):
    """그날 그 모드의 첫 알림만 기록한다(같은 날 다시 돌린 결과는 알림이 아니므로)."""
    if any(p["asof"] == asof and p["mode"] == mode for p in t["picks"]):
        return 0
    for h in shown:
        e, s, g = stop_target(h)
        t["picks"].append({"id": f"{asof}-{mode}-{h['code']}", "asof": asof, "mode": mode, "intraday": bool(intraday),
                           "generated": generated, "code": h["code"], "name": h["name"], "mine": h.get("mine", False),
                           "kind": kind_of(h), "feat": feat_of(h), "entry": e, "stop": s, "target": g, "res": {}})
    return len(shown)


def update(t, last_day):
    """채점이 덜 끝난 알림을 last_day(포함)까지의 확정 일봉으로 채점한다."""
    todo = [p for p in t["picks"] if not done(p) and p["asof"] < str(last_day)]
    codes = sorted({p["code"] for p in todo})

    def get(code):
        start = min(p["asof"] for p in todo if p["code"] == code)
        try:
            df = fdr.DataReader(code, start)
            return code, df[(df["Volume"] > 0) & (df.index.date <= last_day)]
        except Exception as e:
            print(f"track {code} failed: {e!r}")
            return code, None

    with ThreadPoolExecutor(8) as ex:
        dfs = dict(ex.map(get, codes))
    for p in todo:
        df = dfs.get(p["code"])
        if df is None:
            continue
        fut = df[df.index > pd.Timestamp(p["asof"])]
        p["res"] = grade(fut, p["entry"], p["stop"], p["target"])
    return len(todo)


def backfill_records():
    if BACKFILL.exists():
        return json.loads(BACKFILL.read_text(encoding="utf-8")).get("recs", [])
    return []


def summary(t, st, bad):
    """알림 머리에 붙일 성과 줄."""
    fin = sorted([p for p in t["picks"] if done(p)], key=lambda p: (p["asof"], p["mode"]))
    lines = []
    if fin:
        r = [p["res"][str(H)]["ret"] for p in fin]
        up = sum(x > 0 for x in r)
        stops = sum(p["res"][str(H)]["exit"] == "손절" for p in fin)
        trend = ""
        if len(fin) >= 40:
            a, b = fin[-20:], fin[-40:-20]
            ra = sum(p["res"][str(H)]["ret"] > 0 for p in a) * 5
            rb = sum(p["res"][str(H)]["ret"] > 0 for p in b) * 5
            trend = f", 최근 20건 {ra}% (그 전 20건 {rb}%)"
        lines.append(f"지난 추천 성과(진입가 매수 가정, 3거래일 뒤): 상승 {up}/{len(fin)}건 {up / len(fin) * 100:.0f}%, "
                     f"평균 {sum(r) / len(r):+.1f}%, 손절 {stops}건{trend}")
    if st["n"]:
        drop = f", 제외 조건: {', '.join(sorted(bad))}" if bad else ""
        lines.append(f"순위에 과거 성적 반영(소급·실제 {st['n']}건, 3일 뒤 상승 평균 {st['base'] * 100:.0f}%){drop}")
    return lines


def recap(t, mode):
    """3거래일 채점이 가장 최근 거래일로 막 끝난 같은 모드 추천의 등락 정리 (2026-12-10 justin 요청)."""
    days = [r["d"] for p in t["picks"] for r in (p.get("res") or {}).values()]
    if not days:
        return []
    last = max(days)
    ps = [p for p in t["picks"] if p["mode"] == mode and done(p) and p["res"][str(H)]["d"] == last]
    if not ps:
        return []
    ps.sort(key=lambda p: -p["res"][str(H)]["ret"])
    rets = [p["res"][str(H)]["ret"] for p in ps]
    up = sum(r > 0 for r in rets)
    stops = sum(p["res"][str(H)]["exit"] == "손절" for p in ps)
    asof = min(p["asof"] for p in ps)
    when = f"{asof[5:].replace('-', '/')} " + ("종가 기준 아침 추천" if mode == "am" else "오후 추천")
    lines = [f"3거래일 전 추천 결과 ({when}, 진입가 매수 가정): 상승 {up}/{len(ps)}건, 평균 {sum(rets) / len(rets):+.1f}%, 손절 {stops}건"]
    for p in ps:
        path = []
        for k in range(1, H + 1):
            r = p["res"][str(k)]
            path.append(f"{k}일 {r['ret']:+.1f}%")
            if r["exit"]:
                path[-1] += f" {r['exit']}"
                break
        lines.append(f"• {'★' if p.get('mine') else ''}{p['name']} 진입 {p['entry']:,}: {', '.join(path)}")
    return lines
