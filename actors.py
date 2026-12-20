"""俳優別の出演予定ページを作る。

材料は schedule.py が出力した docs/schedule/schedule.json（作品ごとの出演者 cast）。
宝塚歌劇・劇団四季は対象外。出演者の表記をそろえ、俳優ごとに出演作を横バーで並べる。
"""
from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STAFF = re.compile(r"演出|音楽|振付|台本|脚本|翻訳|訳詞|美術|照明|衣裳|衣装|原作|作曲|作詞|作・|^作$|プロデュース|監修|企画|制作|主催|指揮|編曲")
JUNK = re.compile(r"\d|https?|www\.|\.com|公演|中止|ほか|以上|五十音|順不同|予定|変更|チーム|TEAM|info|schedule|^and$|more|出演|キャスト|"
                  r"[<>＜＞\[\]［］「」『』…・]{2,}|^[a-z]+$|^[A-Za-z]{1,3}$|株式会社|社$|劇団$|ダブル|トリプル|Wキャスト|スウィング")


def clean_name(raw: str) -> str | None:
    t = unicodedata.normalize("NFKC", raw or "").strip()
    t = re.sub(r"^[◆◇●○■□・\-–—]+", "", t)
    if t.startswith("※"):
        return None
    t = re.sub(r"※.*$", "", t)
    m = re.match(r"^【([^】]*)】(.*)$", t)
    if m:
        if STAFF.search(m.group(1)):
            return None
        t = m.group(2)
    t = re.sub(r"^【[^】]*$|^[^【]*】", "", t)                       # 片側だけの括弧
    if ":" in t:                                                       # 「役:名前」
        t = t.split(":")[-1]
    t = re.sub(r"^(ゲスト|スペシャルゲスト|special guest)", "", t, flags=re.I)
    t = re.sub(r"\s+", "", t).strip("・/、,")
    longest = 20 if re.search(r"[・=＝]", t) else 12          # 外国名は長め
    if not (2 <= len(t) <= longest) or JUNK.search(t):
        return None
    return t


def build(sched: dict, today: dt.date) -> dict:
    actors: dict[str, list[dict]] = {}
    for r in sched["runs"]:
        if r["p"] == "closed" or r["co"] in ("takara", "shiki") or r.get("genre") != "ミュージカル":
            continue                                   # ミュージカルのみ
        if re.search(r"宝塚歌劇|劇団四季", r["title"]):
            continue
        seen = set()
        for raw in r.get("cast") or []:
            n = clean_name(raw)
            if not n or n in seen:
                continue
            seen.add(n)
            actors.setdefault(n, []).append({
                "title": r["title"], "t": r["t"], "from": r["from"], "to": r["to"], "p": r["p"],
                "co": r["co"], "url": r["url"], "genre": r["genre"]})
    horizon = (today + dt.timedelta(days=365)).isoformat()
    out = []
    for n, runs in actors.items():
        runs.sort(key=lambda x: x["from"])
        upcoming = [x for x in runs if x["to"] >= today.isoformat()]
        if not upcoming:
            continue
        out.append({"name": n, "runs": upcoming,
                    "n1y": sum(1 for x in upcoming if x["from"] <= horizon),
                    "musical": any(x["genre"] == "ミュージカル" for x in upcoming)})
    out.sort(key=lambda a: (-a["n1y"], a["name"]))
    return {"generated": sched["generated"], "today": today.isoformat(), "start": sched["start"],
            "end": sched["end"], "actors": out}


def render(data: dict) -> str:
    tpl = (ROOT / "templates" / "actors.html").read_text("utf-8")
    return tpl.replace("/*__DATA__*/null", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))


def main():
    sched = json.loads((ROOT / "docs" / "schedule" / "schedule.json").read_text("utf-8"))
    today = dt.date.fromisoformat(sched.get("today") or dt.date.today().isoformat())
    data = build(sched, today)
    out = ROOT / "docs" / "actors"
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(render(data), "utf-8")
    (out / "actors.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    print(f"俳優 {len(data['actors'])}人（ミュージカル出演あり {sum(a['musical'] for a in data['actors'])}人）")


if __name__ == "__main__":
    main()
