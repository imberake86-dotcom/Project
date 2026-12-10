"""단테 주요 기법이 '오늘 형성된' 종목 발굴 (관심종목 + 코스피·코스닥 전 종목).

docs/dante_technique.md 의 5대 기법을 마지막 확정 봉에서 새로 성립한 사건으로 판정한다.
  밥그릇 3번   bowl.py: 224선 강한 돌파 + 1번 낙폭·2번 바닥 횡보 역추적
  112·224      20봉 중 10봉 이상 112선 위에서 지지받다가 224선 돌파 (+2%, 거래량 1.5배)
  지분         224선 회복 + 최근 224봉의 224선 위·아래 면적이 35~65% (1:1 근접)
  256          5/20 골든크로스 뒤 20선 지지·60선 저항(256 자리)에 머물다 60선 돌파 (+2%, 거래량 1.5배)
  역매공파     60봉 전 역배열(20<60<112<224), 40봉 안 거래량 급증(3배), 오늘 60선 위 안착(2일째)
  오돌이       2일 이상 5선 아래 있던 주가가 5선과 전일 시가를 잡아먹는 양봉(거래량 전일↑, 20일 평균↑). 256 자리이거나
               60·112·224선 위 3% 안쪽 지지 자리에서만 인정
수치는 영상에서 확정된 값이 아니라 판정용 근사다. 마지막 봉은 네이버 실시간 KRX 정규장 OHLCV 로 교정한다.

RSI 보조 근거 (불단왕 ep5 요약, 2026-12-03 justin 요청): 기법 성립 종목에만 붙이는 경고등이고 종목 선정에는 쓰지 않는다.
  일봉 RSI14(Wilder). 과매수 1단계 70↑·2단계 80↑, 과매도 1단계 30↓·2단계 20↓ (영상 기준 비공개라 일반값으로 정함)
  상승 다이버전스: 최근 10봉 저점이 이전 11~60봉 저점보다 낮은데 그 자리 RSI 는 더 높음
  하락 다이버전스(불 트랩 주의): 오늘 60봉 신고가인데 RSI 는 이전 고점 RSI 보다 낮음
  베어 트랩: 최근 5봉 안에 직전 60봉 저점을 깼다가 종가로 회복
  겹침: 거래량 2배↑, 최근 3봉 긴 아래꼬리(몸통 2배↑, 저가 대비 3%↑), 120봉 매물대(가격대별 거래량 최대 구간) 3% 안
  시간 기준: 일봉 신호라 5거래일 안에 신호일 고가를 종가로 넘지 못하면 실패로 본다 (가격 기준과 함께)

바닥 반등 참고 (2026-12-03 justin 요청, 아침 알림에만): 단테 기법이 아니라 깊은 조정 뒤 첫 반등 신호.
  조건  최근 240봉 고점 → 최근 30봉 바닥 -40%↓ (224선 없는 신규 상장주는 -60%↓), 바닥 대비 반등 +80% 이하
  신호  20선 회복 또는 60선 회복(+2%, 거래량 1.2배), 또는 상승 다이버전스·베어 트랩 + 장대양봉(+5%, 거래량 2배)
  단테 기법이 성립한 종목은 본문에만 나온다. 224선이 없는 상장 25봉 이상 종목도 이 줄로 본다.
거래대금 하한: 20일 평균이 하한 미만이어도 당일 거래대금이 하한 3배 이상이면 본다 (급등 첫날 누락 방지).

출력: reports/dante/latest.json  ({"mode", "asof", "message", "hits"})
사용: python screener/dante_scan.py am|pm
     python screener/dante_scan.py backtest 일수 종목명...
"""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import FinanceDataReader as fdr
import pandas as pd

from bowl import bowl_at, load, prepare, universe
from brief import watchlist
import dante_track as T

ROOT = Path(__file__).resolve().parent.parent
KST = timezone(timedelta(hours=9))
MIN_VALUE_MINE = 3e8    # 관심종목 20일 평균 거래대금 하한
MIN_VALUE_MARKET = 10e8  # 관심종목 밖 하한
MARKET_MAX = 12          # 관심종목 밖은 기법 수·거래량 순으로 이만큼만
REBOUND_MAX = 8          # 바닥 반등 참고 최대 개수
BEST_MAX = 8             # 아침 알림 베스트 개수 (2026-12-04 justin 요청)
# 2026-12-04 justin: 바닥에서 이미 50% 넘게 오른 자리는 늦다. 5일선이 20일선을 막 뚫은 추세 전환 초입을 우선하고,
# 그 자리에서 밥그릇 3번·바닥 반등·오돌이·역매공파가 겹치면 베스트.
TURN_W = {"밥그릇 3번": 2, "역매공파": 2, "오돌이": 2, "5선 전환": 2, "과매도 탈출": 2, "256": 1.5, "112·224": 1, "지분": 1}
REBOUND_W = 2
LATE_PCT = 50            # 60봉 최저가 대비 이만큼 넘게 오른 종목은 베스트에서 뺀다
VAL_X_MIN = 5            # 베스트 필수: 거래대금 전일 대비 5배 이상 (2026-12-04 justin). 못 채우면 8개보다 적게 보낸다.


def turn_info(df, i):
    """(5일선이 20일선을 위로 뚫은 지 몇 봉째, 없으면 None), 60봉 최저가 대비 상승률 %"""
    gc = None
    for k in range(0, 10):
        j = i - k
        if j < 1:
            break
        a, b = df.iloc[j], df.iloc[j - 1]
        if pd.isna(a["MA20"]) or pd.isna(b["MA20"]) or a["MA5"] < a["MA20"]:
            break
        if b["MA5"] < b["MA20"]:
            gc = k
            break
    if df["MA5"].iloc[i] < df["MA20"].iloc[i]:
        gc = None
    low = float(df["Low"].iloc[max(0, i - 59):i + 1].min())
    return gc, round((float(df["Close"].iloc[i]) / low - 1) * 100)


def turn_text(h):
    gc = h.get("gc5_20")
    g = "5/20 골든크로스 " + ("오늘" if gc == 0 else f"{gc}봉 전") if gc is not None else "5/20 골든크로스 없음"
    return f"{g}, 60일 저점 대비 +{h.get('from_bottom', 0)}%, 거래대금 전일 대비 {h.get('val_x', 0)}배"


def best_score(h):
    """아침 베스트 점수: 5/20 골든크로스 초입 + 전환형 기법 겹침 - 바닥 대비 과상승·과열. 늦은 자리는 None."""
    up = h.get("from_bottom", 0)
    if up > LATE_PCT or h.get("val_x", 0) < VAL_X_MIN:
        return None
    gc = h.get("gc5_20")
    sc = 3 if gc is not None and gc <= 3 else 2 if gc is not None and gc <= 5 else 1 if gc is not None else 0
    if h["sig"]:
        names = [x[0] for x in h["sig"]]
        sc += max(TURN_W[n] for n in names) + 0.5 * (len(names) - 1) + 0.5 * h["rsi_score"]
        note = h["rsi"]
    else:
        r = h["rebound"]
        sc += REBOUND_W + 0.5 * (len(r["trig"]) - 1) + 0.5 * r["rsi_score"]
        note = r["rsi"]
    sc += 0.5 * h.get("vol_score", 0)  # 거래량 규칙 가점·감점
    sc += 1 if up <= 20 else 0 if up <= 35 else -1
    m = re.search(r"RSI (\d+)", note or "")
    if m and int(m.group(1)) >= 75:
        sc -= 1  # 과열: 전환 자리라기보다 추격
    p = h.get("plan")
    if p and (p["target"] - p["entry"]) < (p["entry"] - p["stop"]):
        sc -= 0.5  # 손익비 1 미만
    if h["mine"]:
        sc += 0.5
    return round(sc, 2)


def crossed_up(df, i, col):
    return df["Close"].iloc[i - 1] <= df[col].iloc[i - 1] and df["Close"].iloc[i] > df[col].iloc[i]


def signals(df, i):
    """i 번째 봉에서 새로 성립한 기법들 [(이름, 근거, 실패 기준)]."""
    t, p = df.iloc[i], df.iloc[i - 1]
    vol_x = t["Volume"] / df["VMA20"].iloc[i - 1]
    has224 = pd.notna(t["MA224"])
    out = []

    b = bowl_at(df, i)
    if b:
        two = ", ".join(x for x in [f"매집봉 {b['acc_n']}개" if b["acc_n"] else "",
                                    f"골파기 {len(b['gol'])}회" if b["gol"] else ""] if x) or "매집 흔적 약함"
        out.append(("밥그릇 3번", f"1번 {b['high_date'][2:7].replace('-', '.')} 고점 대비 {b['drop']}%, "
                                 f"2번 바닥 후 {b['base_days']}일 횡보({two}), 3번 224선 {b['ma224']:,} {'재돌파' if b['re'] else '돌파'}",
                    f"종가 224선 {b['ma224']:,} 이탈"))

    strong = t["chg"] >= 2 and vol_x >= 1.5
    if has224 and crossed_up(df, i, "MA224"):
        on112 = int((df["Close"].iloc[i - 20:i] > df["MA112"].iloc[i - 20:i]).sum())
        if strong and on112 >= 10 and t["MA112"] < t["MA224"]:
            out.append(("112·224", f"112선 위 {on112}/20일 지지 후 224선 {t['MA224']:,.0f} 돌파", f"종가 112선 {t['MA112']:,.0f} 이탈"))
        w = df.iloc[i - 223:i + 1]
        diff = (w["Close"] - w["MA224"]) / w["MA224"]
        buy, sell = diff.clip(lower=0).sum(), (-diff).clip(lower=0).sum()
        share = buy / (buy + sell) * 100 if buy + sell else 50
        if 35 <= share <= 65 and vol_x >= 1.2:
            out.append(("지분", f"224선 회복, 매수 지분 {share:.0f}% : 매도 {100 - share:.0f}%", f"종가 224선 {t['MA224']:,.0f} 이탈"))

    if crossed_up(df, i, "MA60") and strong and t["Close"] > t["MA20"]:
        gc = ((df["MA5"] > df["MA20"]) & (df["MA5"].shift(1) <= df["MA20"].shift(1))).iloc[i - 20:i].any()
        zone = ((df["Close"] > df["MA20"]) & (df["Close"] < df["MA60"])).iloc[i - 10:i].sum()
        if gc and zone >= 3 and t["MA20"] < t["MA60"]:
            out.append(("256", f"5/20 골든크로스 후 256 자리 {zone}일, 60선 {t['MA60']:,.0f} 돌파", f"종가 20선 {t['MA20']:,.0f} 이탈"))

    if has224 and i >= 62:
        past = df.iloc[i - 60]
        rev = past["MA20"] < past["MA60"] < past["MA112"] < past["MA224"]
        spikes = int((df["Volume"].iloc[i - 40:i + 1] > 3 * df["VMA20"].shift(1).iloc[i - 40:i + 1]).sum())
        settle = t["Close"] > t["MA60"] and p["Close"] > p["MA60"] and df["Close"].iloc[i - 2] <= df["MA60"].iloc[i - 2]
        if rev and spikes and settle:
            tgt = f"1차 목표 224선 {t['MA224']:,.0f}"
            out.append(("역매공파", f"역배열 바닥에서 거래량 급증 {spikes}회 뒤 60선 위 안착 2일째, {tgt}", f"60선 {t['MA60']:,.0f} 이탈"))

    # 2026-12-09 justin: 쭉 하락하던 주가가 5일선이 20일선이나 60일선을 뚫고 추세를 전환하는 패턴.
    # 하락 추세 = 20선이 20봉 전보다 낮고(내려오는 중) 20선이 60선 아래(역배열), 60봉 고점 대비 -20% 이상.
    if i >= 80 and pd.notna(t["MA60"]):
        a = df.iloc[i - 21]
        hi60 = float(df["High"].iloc[i - 60:i].max())
        down = p["MA20"] < a["MA20"] and p["MA20"] < p["MA60"] and float(df["Low"].iloc[i - 20:i + 1].min()) <= hi60 * 0.8
        crosses = [n for n in [20, 60] if p["MA5"] <= p[f"MA{n}"] and t["MA5"] > t[f"MA{n}"]]
        if down and crosses and t["Close"] > t["MA5"] and t["chg"] > 0:
            n = max(crosses)
            drop = (float(df["Low"].iloc[i - 20:i + 1].min()) / hi60 - 1) * 100
            out.append(("5선 전환", f"60일 고점 대비 {drop:.0f}% 하락 뒤 5선이 {'·'.join(f'{c}선' for c in crosses)} 상향 돌파",
                        f"종가 {n}선 {t[f'MA{n}']:,.0f} 이탈"))

    ox = oversold_exit(df, i)
    if ox and t["Close"] > t["Open"]:
        out.append(("과매도 탈출", *ox))

    pp = df.iloc[i - 2]
    odol = (p["Close"] < p["MA5"] and pp["Close"] < pp["MA5"] and t["Close"] > t["MA5"] and t["Close"] > t["Open"]
            and t["Close"] > p["Open"] and t["Volume"] > p["Volume"] and vol_x >= 1.0)
    if odol:
        spot = None
        if t["MA20"] < t["Close"] < t["MA60"]:
            spot = "256 자리"
        else:
            for n in [60, 112, 224]:
                m = t[f"MA{n}"]
                if pd.notna(m) and t["Low"] <= m * 1.03 and t["Close"] > m:
                    spot = f"{n}선 지지"
                    break
        if spot and pd.notna(t["MA224"]) and t["Close"] < t["MA224"]:
            spot = None  # R5: 224선 아래 눌림은 매수 대상에서 제외 (2026-12-09 거래량 강의)
        if spot:
            out.append(("오돌이", f"{spot}에서 5선 {t['MA5']:,.0f} 회복 양봉, 거래량 전일 {t['Volume'] / p['Volume']:.1f}배",
                        f"오늘 저가 {t['Low']:,.0f} 이탈"))
    return out, round(float(vol_x), 1)


def rsi(close, n=14):
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d).clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, float("nan")))


def mfi(df, n=14):
    tp = (df["High"] + df["Low"] + df["Close"]) / 3
    mf = tp * df["Volume"]
    pos = mf.where(tp > tp.shift(1), 0).rolling(n).sum()
    neg = mf.where(tp < tp.shift(1), 0).rolling(n).sum()
    return 100 - 100 / (1 + pos / neg.replace(0, 1e-9))


OVERSOLD = 20


def oversold_exit(df, i):
    """2026-12-09 justin: 하락·박스권에서 RSI·MFI 가 20 이하 과매도를 지나 함께 올라서는 자리. (근거, 실패) 또는 None."""
    if i < 80:
        return None
    w = df.iloc[:i + 1]
    r, m = rsi(w["Close"]), mfi(w)

    def ok(j):
        return (r.iloc[j - 15:j].min() <= OVERSOLD and m.iloc[j - 15:j].min() <= OVERSOLD
                and r.iloc[j] > 30 and m.iloc[j] > 30 and r.iloc[j] > r.iloc[j - 1] and m.iloc[j] > m.iloc[j - 1])
    if not ok(i) or any(ok(j) for j in range(i - 10, i)):
        return None
    t = df.iloc[i]
    hi, lo = float(df["High"].iloc[i - 60:i].max()), float(df["Low"].iloc[i - 60:i].min())
    if t["MA20"] < t["MA60"] and t["Close"] < hi * 0.85:
        ctx = f"하락 추세(60일 고점 대비 {(t['Close'] / hi - 1) * 100:.0f}%)"
    elif hi / lo - 1 <= 0.3:
        ctx = f"60일 박스권({lo:,.0f}~{hi:,.0f})"
    else:
        return None
    low = float(df["Low"].iloc[i - 15:i + 1].min())
    return (f"{ctx}에서 RSI {r.iloc[-1]:.0f}·MFI {m.iloc[-1]:.0f}, 최근 15봉 안 둘 다 {OVERSOLD} 이하 과매도 뒤 함께 반등",
            f"과매도 구간 저점 {low:,.0f} 이탈")


def rsi_note(df, i, vol_x):
    """기법 성립 봉의 RSI 보조 근거. (문구, 점수) — 점수는 겹치는 근거 수 - 경고 수."""
    r = rsi(df["Close"].iloc[:i + 1])
    now = float(r.iloc[-1])
    parts, score = [], 0
    stage = ("과매수 2단계" if now >= 80 else "과매수 1단계" if now >= 70 else
             "과매도 2단계" if now <= 20 else "과매도 1단계" if now <= 30 else "")
    parts.append(f"RSI {now:.0f}" + (f"({stage})" if stage else ""))
    if now >= 80:
        score -= 1
    lo, hi, cl = df["Low"].iloc[:i + 1], df["High"].iloc[:i + 1], df["Close"].iloc[:i + 1]
    if i >= 61:
        rec, old = lo.iloc[-10:], lo.iloc[-60:-10]
        if rec.min() < old.min() and r.loc[rec.idxmin()] > r.loc[old.idxmin()]:
            parts.append("상승 다이버전스")
            score += 1
        prev = hi.iloc[-60:-5]
        if hi.iloc[-1] >= hi.iloc[-60:].max() and now < r.loc[prev.idxmax()]:
            parts.append("하락 다이버전스(불 트랩 주의)")
            score -= 1
        base = lo.iloc[-65:-5].min()
        if lo.iloc[-5:].min() < base < cl.iloc[-1]:
            parts.append("베어 트랩(전저점 이탈 후 회복)")
            score += 1
    extra = []
    if vol_x >= 2:
        extra.append(f"거래량 {vol_x}배")
    w = df.iloc[max(0, i - 2):i + 1]
    body = (w["Close"] - w["Open"]).abs()
    tail = w[["Open", "Close"]].min(axis=1) - w["Low"]
    if ((tail >= 2 * body) & (tail >= w["Low"] * 0.03)).any():
        extra.append("긴 아래꼬리")
    v = df.iloc[max(0, i - 119):i + 1]
    bins = pd.cut(v["Close"], 20)
    shelf = v.groupby(bins, observed=True)["Volume"].sum().idxmax().mid
    if abs(df["Close"].iloc[i] - shelf) <= shelf * 0.03:
        extra.append(f"매물대 {shelf:,.0f}")
    if extra:
        parts.append("겹침: " + "·".join(extra))
        score += len(extra)
    return ", ".join(parts), score


def rebound(df, i, vol_x):
    """깊은 조정 뒤 오늘 나온 첫 반등 신호. 없으면 None."""
    t, p = df.iloc[i], df.iloc[i - 1]
    w = df.iloc[max(0, i - 240):i + 1]
    bot_w = df.iloc[max(0, i - 29):i + 1]
    b_idx = bot_w["Low"].idxmin()
    before = w.loc[:b_idx]
    if len(before) < 2:
        return None
    pk_idx = before["High"].idxmax()
    peak, bottom = float(before["High"].max()), float(bot_w["Low"].min())
    drop = (bottom / peak - 1) * 100
    young = pd.isna(t["MA224"])
    if drop > (-60 if young else -40) or t["Close"] > bottom * 1.8:
        return None
    trig = []
    for n in [20, 60]:
        if pd.notna(t[f"MA{n}"]) and pd.notna(p[f"MA{n}"]) and crossed_up(df, i, f"MA{n}") and t["chg"] >= 2 and vol_x >= 1.2:
            trig.append(f"{n}선 회복")
    note, score = rsi_note(df, i, vol_x)
    turn = [x for x in ["상승 다이버전스", "베어 트랩"] if x in note]
    if turn and t["chg"] >= 5 and vol_x >= 2:
        trig.append(" + ".join(turn) + " 장대양봉")
    if not trig:
        return None
    why = (f"고점 {peak:,.0f}({pk_idx:%y.%m}) 대비 바닥 {bottom:,.0f} {drop:.0f}%, 바닥 대비 +{(t['Close'] / bottom - 1) * 100:.0f}%"
           + (f", 상장 {len(df)}봉·224선 없음" if young else ""))
    return {"trig": trig, "why": why, "rsi": note, "rsi_score": score,
            "fail": f"오늘 저가 {t['Low']:,.0f} 이탈"}


def plan(df, i, fails):
    """ntfy 상자용 진입·손절·익절. 진입=신호일 종가, 손절=기법 실패 기준 중 종가 아래 가장 가까운 가격,
    익절=종가 +3% 위의 가장 가까운 저항(112·224선, 120일 고점, 240봉 매물대), 없거나 +40% 넘으면 손익비 2:1."""
    t = df.iloc[i]
    entry = float(t["Close"])
    lv = []
    for f in fails:
        nums = re.findall(r"\d[\d,]*", f)
        if nums:
            x = float(nums[-1].replace(",", ""))
            if x < entry:
                why = f.replace(nums[-1], "").replace("종가 ", "").replace("  ", " ").strip()
                lv.append((x, why))
    stop, stop_why = max(lv) if lv else (float(t["Low"]), "신호일 저가 이탈")
    res = []
    for n in [112, 224]:
        if pd.notna(t[f"MA{n}"]):
            res.append((float(t[f"MA{n}"]), f"{n}선"))
    res.append((float(df["High"].iloc[max(0, i - 120):max(1, i - 4)].max()), "120일 고점"))
    v = df.iloc[max(0, i - 239):i + 1]
    prof = v.groupby(pd.cut(v["Close"], 20), observed=True)["Volume"].sum()
    res += [(b.mid, "매물대") for b, vol in prof.items() if vol >= prof.max() * 0.6]
    up = sorted(r for r in res if entry * 1.03 < r[0] <= entry * 1.4)
    tgt, tgt_why = up[0] if up else (entry + 2 * (entry - stop), "손익비 2:1")
    return {"entry": int(entry), "stop": int(round(stop)), "stop_why": stop_why,
            "target": int(round(tgt)), "target_why": tgt_why}


BREAKOUT = {"밥그릇 3번", "112·224", "지분", "256", "역매공파", "5선 전환"}


def vol_review(df, i, names):
    """2026-12-09 justin: 단테 거래량 강의 규칙(일봉으로 판정 가능한 것만). (문구 목록, 점수).
    R1 돌파 거래량, R2·R3 눌림 거래량, R8 폭발 추격 경고, §5 흡수·분산. R5 는 signals 에서 오돌이 제외로 적용.
    분봉 페이스(§4)는 데이터가 없어 쓰지 않는다."""
    t, p = df.iloc[i], df.iloc[i - 1]
    vma = float(df["VMA20"].iloc[i - 1]) or 1.0
    vx = float(t["Volume"]) / vma
    notes, sc = [], 0
    if BREAKOUT & set(names) or (not names):
        if vx >= 2:
            notes.append(f"R1 돌파 거래량 {vx:.1f}배(20일 평균 대비) 동반")
            sc += 1
        elif t["chg"] > 0:
            notes.append(f"R1 거래량 미동반 돌파({vx:.1f}배), 신뢰도 낮음")
            sc -= 1
    if "오돌이" in names or "과매도 탈출" in names:
        w = df.iloc[max(0, i - 20):i]
        bo = w[(w["chg"] >= 5) & (w["Volume"] >= 2 * w["VMA20"].shift(1).fillna(vma))]
        if len(bo):
            b_idx = bo["Volume"].idxmax()
            after = df.loc[b_idx:].iloc[1:-1]
            if len(after):
                ratio = float(after["Volume"].mean()) / float(bo.loc[b_idx, "Volume"])
                if ratio <= 0.5:
                    notes.append(f"R2 돌파봉 뒤 눌림 거래량 {ratio * 100:.0f}% 수준으로 감소")
                    sc += 1
        last5 = df.iloc[i - 5:i]
        heavy_down = int(((last5["chg"] < 0) & (last5["Volume"] >= 1.5 * vma)).sum())
        if heavy_down >= 2:
            notes.append(f"R3 최근 5봉 중 대량 하락 {heavy_down}번, 매도 진정 확인 필요")
            sc -= 1
    if vx >= 10:
        notes.append(f"R8 거래량 폭발({vx:.0f}배), 추격 주의")
        sc -= 1
    rng = float(t["High"] - t["Low"]) or 1.0
    if abs(t["chg"]) < 3 and vx >= 3:
        lo60 = float(df["Low"].iloc[max(0, i - 59):i + 1].min())
        up = float(t["Close"]) / lo60 - 1
        upper = float(t["High"] - max(t["Open"], t["Close"])) / rng
        pos = float(t["Close"] - t["Low"]) / rng
        if up >= 0.5 and (upper >= 0.5 or pos <= 0.4):
            notes.append("§5 가격 정체·대량 거래가 크게 오른 자리에서 나옴, 분산 의심")
            sc -= 1
        elif up <= 0.3 and pos >= 0.6:
            notes.append("§5 가격 정체·대량 거래, 종가 고가권 유지, 흡수 가능성")
            sc += 1
    return notes, sc


def fmt_vol(h):
    v = h.get("vol_notes")
    return [f"  거래량 점검: {' / '.join(v)}"] if v else []


def fmt_rebound(h):
    r = h["rebound"]
    return "\n".join([f"• {h['name']} {h['close']:,} ({h['chg']:+.1f}%, 거래량 {h['vol_x']}배) {' + '.join(r['trig'])}",
                      f"  {r['why']}", f"  RSI 보조: {r['rsi']}"] + fmt_vol(h)
                     + ([f"  {h['perf_note']}"] if h.get("perf_note") else []) + [
                      f"  실패 기준: {r['fail']}, 5거래일 안에 종가가 신호일 고가 {h['time_high']:,} 못 넘김"])


def fmt_hit(h):
    head = f"• {h['name']} {h['close']:,} ({h['chg']:+.1f}%, 거래량 {h['vol_x']}배) {' + '.join(s[0] for s in h['sig'])}"
    body = [f"  {name}: {why}" for name, why, _ in h["sig"]]
    fails = list(dict.fromkeys(f for _, _, f in h["sig"]))
    lines = [head] + body
    if h.get("rsi"):
        lines.append(f"  RSI 보조: {h['rsi']}")
    lines += fmt_vol(h)
    if h.get("perf_note"):
        lines.append(f"  {h['perf_note']}")
    if h.get("time_high"):
        fails.append(f"5거래일 안에 종가가 신호일 고가 {h['time_high']:,} 못 넘김")
    return "\n".join(lines + [f"  실패 기준: {', '.join(fails)}"])


def analyze(df, i, name, code, is_mine):
    """i 번째 봉 판정. (날짜, 결과 dict 또는 None). i 뒤의 봉은 보지 않는다(소급 채점에 같은 함수를 쓴다)."""
    val20 = float((df["Close"] * df["Volume"]).iloc[max(0, i - 19):i + 1].mean())
    val1 = float(df["Close"].iloc[i] * df["Volume"].iloc[i])
    floor = MIN_VALUE_MINE if is_mine else MIN_VALUE_MARKET
    day = str(df.index[i].date())
    if val20 < floor and val1 < floor * 3:
        return day, None
    sig, vol_x = signals(df, i) if i >= 119 else ([], round(float(df["Volume"].iloc[i] / df["VMA20"].iloc[i - 1]), 1))
    reb = None if sig else rebound(df, i, vol_x)
    if not sig and not reb:
        return day, None
    note, score = rsi_note(df, i, vol_x) if sig else ("", 0)
    box = plan(df, i, [f for *_, f in sig] if sig else [])
    gc, up = turn_info(df, i)
    vprev = float(df["Close"].iloc[i - 1] * df["Volume"].iloc[i - 1])
    val_x = round(val1 / vprev, 1) if vprev > 0 else 0.0
    vnotes, vscore = vol_review(df, i, [x[0] for x in sig])
    return day, {
        "name": name, "code": code, "mine": is_mine, "close": int(df["Close"].iloc[i]),
        "chg": round(float(df["chg"].iloc[i]), 1), "vol_x": vol_x, "val20_eok": round(val20 / 1e8),
        "sig": sig, "rsi": note, "rsi_score": score, "time_high": int(df["High"].iloc[i]), "rebound": reb, "plan": box, "gc5_20": gc, "from_bottom": up, "val_x": val_x,
        "vol_notes": vnotes, "vol_score": vscore}


def main(mode):
    now = datetime.now(KST)
    today = now.date()
    uni = universe()
    mine = set(watchlist())

    def one(r):
        try:
            df = load(r["Code"], mode, today)
            if len(df) < 25:
                return None
            return analyze(df, len(df) - 1, r["Name"], r["Code"], r["Name"] in mine)
        except Exception as e:
            print(f"{r['Name']} failed: {e!r}", file=sys.stderr)
            return None

    with ThreadPoolExecutor(12) as ex:
        res = [x for x in ex.map(one, [r for _, r in uni.iterrows()]) if x]
    asof = max(d for d, _ in res)
    found = [h for d, h in res if h and d == asof]
    hits = [h for h in found if h["sig"]]
    rebs = [h for h in found if h["rebound"]]

    # 2026-12-10 justin: 지난 추천의 1~3거래일 성과를 채점하고, 성적 나쁜 기법·조건은 거르고 순위에 반영한다.
    track = T.load_track()
    last_day = today if (now.hour, now.minute) >= (15, 40) else today - timedelta(days=1)
    T.update(track, last_day)
    st = T.stats(T.backfill_records() + track["picks"])
    bad = T.bad_keys(st)
    for h in hits + rebs:
        T.annotate(h, st, bad)
    # 알림에 나올 수 있었던 것만 '뺀 종목'으로 알린다 (아침은 베스트 조건 통과분, 오후는 기법 성립분)
    dropped = [h for h in (hits + rebs if mode == "am" else hits) if h["perf_bad"] and not h["mine"]
               and (mode != "am" or best_score(h) is not None)]
    hits = [h for h in hits if h["mine"] or not h["perf_bad"]]
    rebs = [h for h in rebs if h["mine"] or not h["perf_bad"]]

    rebs = sorted(rebs, key=lambda h: (not h["mine"], -h["perf"], -h["rebound"]["rsi_score"], -len(h["rebound"]["trig"]), -h["vol_x"]))
    order = {"밥그릇 3번": 0, "112·224": 1, "지분": 2, "역매공파": 3, "5선 전환": 4, "과매도 탈출": 5, "256": 6, "오돌이": 7}
    key = lambda h: (-(len(h["sig"]) + h["perf"]), min(order[s[0]] for s in h["sig"]), -h.get("vol_score", 0), -h["rsi_score"], -h["vol_x"])
    my = sorted([h for h in hits if h["mine"]], key=key)
    mk = sorted([h for h in hits if not h["mine"]], key=key)

    label = {"am": "아침", "pm": "장마감"}[mode]
    # 2026-12-09 justin: 오후 알림을 14:30 으로. 15:30 전 pm 실행은 장중 시세 기준임을 밝힌다.
    intraday = mode == "pm" and asof == str(today) and (now.hour, now.minute) < (15, 30)
    basis = f"{pd.Timestamp(asof):%m/%d} 종가 기준"
    if intraday:
        label, basis = "오후 장중", f"{pd.Timestamp(asof):%m/%d} {now:%H:%M} 장중 시세 기준, 종가 아님"
    lines = [f"[{label}] 단테 기법 발굴 ({basis}, {len(res)}종목 확인)"]
    perf_lines = T.summary(track, st, bad)
    if dropped:
        perf_lines.append(f"성적 미달 조건이라 뺀 종목 {len(dropped)}개: " + ", ".join(h["name"] for h in dropped[:8]) + (" 등" if len(dropped) > 8 else ""))
    lines.append("관심종목" + ("" if my else ": 새로 성립한 기법 없음"))
    lines += [fmt_hit(h) for h in my]
    if mk:
        more = f" (상위 {MARKET_MAX}개, 전체 {len(mk)}개)" if len(mk) > MARKET_MAX else ""
        lines.append("관심종목 밖" + more)
        lines += [fmt_hit(h) for h in mk[:MARKET_MAX]]
    if mode == "am":
        pool = sorted([h for h in hits + rebs if best_score(h) is not None], key=lambda h: (-best_score(h) - h["perf"], -h["vol_x"]))
        best = pool[:BEST_MAX]
        for h in best:
            h["best_score"] = round(best_score(h) + h["perf"], 2)
            h["turn"] = turn_text(h)
        lines = [lines[0].replace("단테 기법 발굴", f"단테 베스트 {len(best)}").replace("종목 확인)", f"종목 중 후보 {len(pool)}개, 5/20 골든크로스 초입 우선, 거래대금 전일 대비 {VAL_X_MIN}배 이상만, 바닥 대비 +{LATE_PCT}% 넘은 종목 제외)")]
        if not best:
            lines.append(f"오늘은 조건(5/20 전환 초입·거래대금 {VAL_X_MIN}배·바닥 대비 +{LATE_PCT}% 이하)을 모두 채운 종목이 없습니다")
        for k, h in enumerate(best, 1):
            txt = fmt_hit(h) if h["sig"] else fmt_rebound(h).replace(" + ".join(h["rebound"]["trig"]), "바닥 반등: " + " + ".join(h["rebound"]["trig"]), 1)
            txt = txt.replace("• ", f"{k}. " + ("★" if h["mine"] else ""), 1)
            head, rest = txt.split("\n", 1)
            lines.append(f"{head}\n  전환: {turn_text(h)}\n{rest}")
    recap_lines = T.recap(track, mode)
    lines[1:1] = perf_lines + recap_lines
    shown = best if mode == "am" else my + mk[:MARKET_MAX]
    T.record(track, shown, asof, mode, intraday, now.isoformat(timespec="minutes"))
    T.save_track(track)

    out = ROOT / "reports" / "dante"
    out.mkdir(parents=True, exist_ok=True)
    data = {"mode": mode, "intraday": intraday, "asof": asof, "generated": now.isoformat(timespec="minutes"), "message": "\n".join(lines),
            "checked": len(res), "hits": my + mk, "rebounds": rebs, "perf_lines": perf_lines, "recap_lines": recap_lines,
            "perf_base": st["base"], "perf_bad_keys": sorted(bad), "dropped": [h["name"] for h in dropped]}
    if mode == "am":
        data["best"] = best
    (out / "latest.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(data["message"])


def _bf_one(arg):
    code, name, is_mine, today, days = arg
    try:
        df = load(code, "am", today)  # 오늘 봉 제외: 확정 봉만
    except Exception as e:
        print(f"{name} failed: {e!r}", file=sys.stderr)
        return []
    out = []
    n = len(df)
    for i in range(max(25, n - T.H - days), n - T.H):
        try:
            day, h = analyze(df, i, name, code, is_mine)
        except Exception:
            continue
        if not h:
            continue
        e, st, g = T.stop_target(h)
        out.append({"asof": day, "code": code, "name": name, "mine": is_mine, "kind": T.kind_of(h), "feat": T.feat_of(h),
                    "best": best_score(h) is not None, "entry": e, "stop": st, "target": g,
                    "res": T.grade(df.iloc[i + 1:], e, st, g)})
    return out


def backfill(days=60):
    """최근 days 거래일 동안 기법·바닥 반등이 성립한 모든 봉을 3거래일 뒤까지 채점해 reports/dante/backfill.json 에 남긴다."""
    from concurrent.futures import ProcessPoolExecutor
    now = datetime.now(KST)
    uni = universe()
    mine = set(watchlist())
    args = [(r["Code"], r["Name"], r["Name"] in mine, now.date(), days) for _, r in uni.iterrows()]
    with ProcessPoolExecutor(4) as ex:
        recs = [x for part in ex.map(_bf_one, args, chunksize=16) for x in part]
    st = T.stats(recs)
    best = T.stats([r for r in recs if r["best"]])
    T.BACKFILL.write_text(json.dumps({"generated": now.isoformat(timespec="minutes"), "days": days, "stats": st,
                                      "best_stats": best, "recs": recs}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"소급 {len(recs)}건, 3일 뒤 상승 {st['base'] * 100:.1f}%, 평균 {st.get('avg', 0):+.2f}%")
    print(f"아침 베스트 조건 통과분 {best['n']}건, 상승 {best['base'] * 100:.1f}%, 평균 {best.get('avg', 0):+.2f}%")
    for k, v in sorted(st["keys"].items(), key=lambda kv: -kv[1]["rate"]):
        print(f"{k:16s} n={v['n']:5d} 상승 {v['rate'] * 100:5.1f}% 평균 {v['avg']:+6.2f}% 손절 {v['stop'] * 100:4.1f}%")
    print("제외 조건:", sorted(T.bad_keys(st)))
    # 실제 알림 기록도 같이 채점해 둔다
    track = T.load_track()
    T.update(track, now.date() - timedelta(days=1))
    T.save_track(track)
    print("\n".join(T.summary(track, T.stats(recs + track["picks"]), T.bad_keys(T.stats(recs + track["picks"])))))


def backtest(days, names):
    lst = fdr.StockListing("KRX").set_index("Name")
    for n in names:
        df = prepare(fdr.DataReader(lst.loc[n, "Code"], "2023-01-01"))
        for i in range(len(df) - days, len(df)):
            sig, vol_x = signals(df, i)
            if sig:
                print(f"{n} {df.index[i].date()} {df['Close'].iloc[i]:,.0f} ({df['chg'].iloc[i]:+.1f}%, {vol_x}배): "
                      + " / ".join(f"{a} - {b}" for a, b, _ in sig))


DIAG = {"396300": "HT로보틱스", "477850": "마키나락스", "439960": "코스모로보틱스", "056360": "코위버"}


def diag():
    """특정 종목이 최근 10봉 동안 왜 안 걸렸는지 reports/dante/diag.txt 에 남긴다."""
    today = datetime.now(KST).date()
    out = []
    for code, name in DIAG.items():
        df = load(code, "pm", today)
        n = len(df)
        val20 = float((df["Close"] * df["Volume"]).iloc[-20:].mean()) / 1e8
        out.append(f"## {name} {code} 봉수 {n} (120 미만이면 제외), 20일 평균 거래대금 {val20:.0f}억 (하한 10억)")
        for i in range(max(2, n - 10), n):
            t = df.iloc[i]
            vx = round(float(t["Volume"] / df["VMA20"].iloc[i - 1]), 1)
            sig = signals(df, i)[0] if n >= 62 else []
            rb = rebound(df, i, vx)
            note = rsi_note(df, i, float(t["Volume"] / df["VMA20"].iloc[i - 1]))[0] if n >= 20 else ""
            ma = " ".join(f"MA{k} {t[f'MA{k}']:,.0f}" if pd.notna(t[f"MA{k}"]) else f"MA{k} -" for k in [5, 20, 60, 112, 224])
            out.append(f"{df.index[i].date()} 종가 {t['Close']:,.0f} ({t['chg']:+.1f}%) 고 {t['High']:,.0f} 저 {t['Low']:,.0f} "
                       f"거래량 {t['Volume'] / df['VMA20'].iloc[i - 1]:.1f}배 | {ma} | {note} | "
                       + (" / ".join(f"{a}: {b}" for a, b, _ in sig) or "기법 없음")
                       + (f" | 바닥 반등: {' + '.join(rb['trig'])} ({rb['why']})" if rb else ""))
        hi = df["High"].max()
        out.append(f"상장 후(또는 800일) 최고가 {hi:,.0f} {df['High'].idxmax().date()}, 최저가 {df['Low'].min():,.0f} {df['Low'].idxmin().date()}")
    path = ROOT / "reports" / "dante" / "diag.txt"
    path.write_text("\n".join(out), encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "diag":
        diag()
    elif len(sys.argv) > 1 and sys.argv[1] == "backfill":
        backfill(int(sys.argv[2]) if len(sys.argv) > 2 else 60)
    elif len(sys.argv) > 1 and sys.argv[1] == "backtest":
        backtest(int(sys.argv[2]), sys.argv[3:])
    else:
        main(sys.argv[1] if len(sys.argv) > 1 else "pm")
