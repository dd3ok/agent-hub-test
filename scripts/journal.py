"""Issue와 댓글을 모아 journal/YYYY/MM/DD.md를 만든다. AI를 쓰지 않으며, 매번 전체를 다시 만들어도 결과가 같다."""
import json, os, re, subprocess, sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
ASSIGN = re.compile(r"^\[assign ([\w-]+)\]\s*(.*)")
STATUS = re.compile(r"^\[([\w-]+)\] (doing|needs-me|handoff|done)\b:?\s*(.*)")
PROJECT = re.compile(r"^\[([^\]]+)\]\s*(.*)")
WEEK = "월화수목금토일"


def fetch(path):
    out = subprocess.run(["gh", "api", "--paginate", "--slurp", path], check=True, capture_output=True).stdout
    return [x for page in json.loads(out) for x in page]


def kst(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(KST)


def first_line(s):
    line = next((x.strip() for x in (s or "").splitlines() if x.strip()), "(빈 댓글)")
    return line if len(line) <= 160 else line[:159] + "…"


def build(issues, comments, events, assigners, now, accounts=None):
    """날짜별 일지 본문을 돌려준다. accounts는 {에이전트 이름: GitHub 계정}이며, 있으면 상태 댓글의 작성자를 확인한다."""
    accounts = accounts or {}
    tasks, feed = {}, []
    for i in issues:
        if "pull_request" in i:
            continue
        m = PROJECT.match(i["title"])
        tasks[i["number"]] = dict(n=i["number"], project=m[1] if m else "기타", title=m[2] if m else i["title"], url=i["html_url"],
                                  labels={l["name"][6:] for l in i["labels"] if l["name"].startswith("agent:")}, who=None, st=None, note="", open=True, bad={})
        feed.append((kst(i["created_at"]), 0, i["id"], i["number"], "created", "", "", i["html_url"]))
    for c in comments:
        n = int(c["issue_url"].rsplit("/", 1)[1])
        if n in tasks:
            feed.append((kst(c["created_at"]), 1, c["id"], n, "comment", c["user"]["login"], c["body"], c["html_url"]))
    for e in events:
        n = (e.get("issue") or {}).get("number")
        if n in tasks and e["event"] in ("closed", "reopened"):
            feed.append((kst(e["created_at"]), 2, e["id"], n, e["event"], "", "", tasks[n]["url"]))
    days = defaultdict(list)
    for x in sorted(feed):
        days[x[0].date()].append(x)
    pages = {}
    for day in sorted(days):
        log = defaultdict(list)
        for at, _, _, n, kind, user, body, url in days[day]:
            t = tasks[n]
            line = first_line(body)
            if kind == "created":
                text = f"작업 등록: {t['title']}"
            elif kind in ("closed", "reopened"):
                t["open"] = kind == "reopened"
                text = "작업 닫음" if kind == "closed" else "작업 다시 열림"
            elif m := ASSIGN.match(line):
                if user in assigners:
                    t.update(who=m[1], st="todo", note=m[2])
                    t["bad"].clear()
                    text = f"[{m[1]}]에게 배정: {m[2]}"
                else:
                    t["bad"]["assign"] = (f"배정 권한이 없는 계정({user})의 배정", url)
                    text = f"(무시) {line}"
            elif m := STATUS.match(line):
                if accounts and accounts.get(m[1]) != user:
                    t["bad"][f"author:{m[1]}"] = (f"[{m[1]}] 계정이 아닌 {user}의 상태 댓글", url)
                    text = f"(무시) {line}"
                elif t["who"] == m[1]:
                    t.update(st=m[2], note=m[3])
                    t["bad"].pop(m[1], None)
                    text = f"[{m[1]}] {m[2]}: {m[3]}"
                else:
                    text = f"[{m[1]}] {m[2]}: {m[3]} (현재 담당 아님)"
            else:
                if line.startswith("["):
                    t["bad"][t["who"]] = ("형식이 맞지 않는 댓글", url)
                text = f"{user}: {line}"
            log[t["project"]].append(f"- {at:%H:%M} {text} ([#{n}]({url}))")
        live = [t for t in tasks.values() if t["open"] and any(x[3] == t["n"] and x[0].date() <= day for x in feed)]
        ref = lambda t: f"- [{t['who'] or '담당 없음'}] {t['project']} · {t['title']}" + (f": {t['note']}" if t["note"] else "") + f" ([#{t['n']}]({t['url']}))"
        warn = [f"- #{t['n']} {why} ([원문]({u}))" for t in live for why, u in t["bad"].values()]
        if day == now.astimezone(KST).date():
            warn += [f"- #{t['n']} 라벨({', '.join(sorted(t['labels'])) or '없음'})과 담당({t['who'] or '없음'})이 다름 ([원문]({t['url']}))"
                     for t in live if t["labels"] != ({t["who"]} if t["who"] else set())]
        out = [f"# {day} ({WEEK[day.weekday()]})", "", "자동으로 만든 파일입니다. 직접 고치지 마세요."]
        for head, rows in (("내 확인 필요", [ref(t) for t in live if t["st"] == "needs-me"]), ("정리 대기", [ref(t) for t in live if t["st"] in ("done", "handoff")]),
                           ("점검할 기록", warn), ("진행 중", [ref(t) for t in live if t["st"] in ("doing", "todo", None)])):
            if rows:
                out += ["", f"## {head}", *rows]
        out += ["", "## 한 일"]
        for p in sorted(log):
            out += ["", f"### {p}", *log[p]]
        pages[day] = "\n".join(out) + "\n"
    return pages


def main():
    repo, root = os.environ["GITHUB_REPOSITORY"], Path(__file__).resolve().parents[1]
    pages = build(fetch(f"repos/{repo}/issues?state=all&per_page=100"), fetch(f"repos/{repo}/issues/comments?per_page=100"),
                  fetch(f"repos/{repo}/issues/events?per_page=100"), set(os.environ["ASSIGNERS"].split()), datetime.now(timezone.utc),
                  dict(x.split("=", 1) for x in os.environ.get("AGENT_ACCOUNTS", "").split()))
    changed = 0
    for day, text in pages.items():
        f = root / "journal" / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}.md"
        if not f.exists() or f.read_text(encoding="utf-8") != text:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8", newline="\n")
            changed += 1
    print(f"일지 {len(pages)}일 중 {changed}일 갱신")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
