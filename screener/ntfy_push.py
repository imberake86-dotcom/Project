"""reports/dante/latest.json 의 message 를 ntfy 토픽(환경변수 NTFY_TOPIC)으로 보낸다.

ntfy 메시지는 4KB 를 넘으면 첨부파일로 바뀌므로 종목(•) 경계에서 잘라 여러 개로 보낸다.
python ntfy_push.py [json 경로]   또는   python ntfy_push.py --test
"""
import json, os, sys, urllib.request

LIMIT = 3800  # bytes


def chunks(text):
    head, *rest = text.split("\n• ")
    items = [head] + ["• " + r for r in rest]
    out, cur = [], ""
    for it in items:
        cand = it if not cur else cur + "\n" + it
        if cur and len(cand.encode()) > LIMIT:
            out.append(cur)
            cur = it
        else:
            cur = cand
    return out + [cur] if cur else out


def send(topic, title, body, prio=4, tags=None, click=None):
    m = {"topic": topic, "title": title, "message": body, "priority": prio}
    if tags:
        m["tags"] = tags
    if click:
        m["click"] = click
    data = json.dumps(m).encode()
    req = urllib.request.Request("https://ntfy.sh", data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        print("sent", title, r.status)


def main():
    topic = os.environ["NTFY_TOPIC"].strip()
    if "--test" in sys.argv:
        send(topic, "단테 알림 시험", "ntfy 연결 시험입니다. 이 알림이 보이면 아침·장마감 알림도 여기로 옵니다.", 3)
        return
    d = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "reports/dante/latest.json", encoding="utf-8"))
    if all(h.get("plan") for h in d.get("hits", []) + d.get("rebounds", [])):
        return boxes(topic, d)
    msg = d["message"].strip()
    title = msg.split("\n", 1)[0]
    parts = chunks(msg.split("\n", 1)[1] if "\n" in msg else msg)
    for k, p in enumerate(parts, 1):
        send(topic, title + (f" ({k}/{len(parts)})" if len(parts) > 1 else ""), p)


MARKET_MAX, REBOUND_MAX = 12, 8


def pct(a, b):
    return f"{(a / b - 1) * 100:+.1f}%"


def box(h, reb=False):
    """종목 하나 = 알림 하나. 제목에 종목·기법, 본문은 진입/손절/익절 고정 칸 + 이유."""
    p = h["plan"]
    e = p["entry"]
    if reb:
        r = h["rebound"]
        kind, why = "바닥 반등", [" + ".join(r["trig"]), r["why"]]
    else:
        kind, why = "+".join(s[0] for s in h["sig"]), [f"{n}: {w}" for n, w, _ in h["sig"]]
    title = ("★ " if h["mine"] else "") + f"{h['name']} · {kind}"
    rr = (p["target"] - e) / max(e - p["stop"], 1)
    lines = [f"진입  {e:,}  신호일 종가 ({h['chg']:+.1f}%)",
             f"손절  {p['stop']:,}  {pct(p['stop'], e)}  {p['stop_why']}",
             f"익절  {p['target']:,}  {pct(p['target'], e)}  {p['target_why']}",
             f"손익비 1 : {rr:.1f}",
             "━━━━━━━━━━━━",
             "이유"] + ([f"· 전환: {h['turn']}"] if h.get("turn") else []) + [f"· {w}" for w in why]
    rsi = h["rebound"]["rsi"] if reb else h.get("rsi")
    if rsi:
        lines.append(f"· {rsi}")
    for v in h.get("vol_notes") or []:
        lines.append(f"· {v}")
    if h.get("perf_note"):
        lines.append(f"· {h['perf_note']}")
    lines.append(f"· 5거래일 안에 종가 {h['time_high']:,} 못 넘으면 실패")
    return title, "\n".join(lines)


def boxes(topic, d):
    label = "오후 장중" if d.get("intraday") else {"am": "아침", "pm": "장마감"}.get(d["mode"], d["mode"])
    if "best" in d:  # 아침: 추세 전환 가중 베스트 N개만
        seq = d["best"]
        items = []
        for k, h in enumerate(seq, 1):
            t, b = box(h, not h["sig"])
            items.append((f"{k}. {t}", b, 4 if k <= 3 else 3))
        mine, mk, rebs = [h for h in seq if h["mine"]], [h for h in seq if not h["mine"]], []
    else:
        hits = d["hits"]
        mine = [h for h in hits if h["mine"]]
        mk = [h for h in hits if not h["mine"]][:MARKET_MAX]
        rebs = d.get("rebounds", [])[:REBOUND_MAX] if d["mode"] == "am" else []
        seq = mine + mk + rebs
        items = [box(h) + (4 if h["mine"] else 3,) for h in mine + mk] + [box(h, True) + (2,) for h in rebs]
    # 알림 목록은 최신이 위로 오므로 순위 낮은 것부터 보내고 요약을 마지막에 보낸다.
    for (title, body, prio), h in reversed(list(zip(items, seq))):
        send(topic, title, body, prio, ["chart_with_upwards_trend"] if prio >= 3 else ["mag"],
             f"https://m.stock.naver.com/domestic/stock/{h['code']}/total")
    if d.get("recap_lines"):  # 3거래일 전 추천 결과 (2026-12-10 justin)
        rc = d["recap_lines"]
        send(topic, "3거래일 전 추천 결과", "\n".join(rc)[:3800], 3, ["memo"])
    date = d["asof"][5:].replace("-", "/")
    if "best" in d:
        head = f"베스트 {len(seq)}개 (추세 전환 자리 우선, ★ 관심종목 {len(mine)}개)"
    else:
        head = f"관심종목 {len(mine)}개 · 관심 밖 {len(mk)}개" + (f" · 바닥 반등 {len(rebs)}개" if rebs else "")
    summary = head + f"\n{d['checked']}종목 확인. 종목별 알림을 눌러 보세요."
    if d.get("perf_lines"):
        summary += "\n" + "\n".join(d["perf_lines"])
    send(topic, f"[{label}] 단테 {date} " + ("장중 시세 기준" if d.get("intraday") else "종가 기준"), summary if items else "오늘은 조건을 모두 채운 종목이 없습니다", 3, ["bell"])


if __name__ == "__main__":
    main()
