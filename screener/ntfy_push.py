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


def send(topic, title, body, prio=4):
    data = json.dumps({"topic": topic, "title": title, "message": body, "priority": prio}).encode()
    req = urllib.request.Request("https://ntfy.sh", data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        print("sent", title, r.status)


def main():
    topic = os.environ["NTFY_TOPIC"].strip()
    if "--test" in sys.argv:
        send(topic, "단테 알림 시험", "ntfy 연결 시험입니다. 이 알림이 보이면 아침·장마감 알림도 여기로 옵니다.", 3)
        return
    d = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "reports/dante/latest.json", encoding="utf-8"))
    msg = d["message"].strip()
    title = msg.split("\n", 1)[0]
    parts = chunks(msg.split("\n", 1)[1] if "\n" in msg else msg)
    for k, p in enumerate(parts, 1):
        send(topic, title + (f" ({k}/{len(parts)})" if len(parts) > 1 else ""), p)


if __name__ == "__main__":
    main()
