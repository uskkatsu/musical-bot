#!/usr/bin/env python3
"""
主要劇場の長期上演スケジュール（劇場ごとの横バー表示）を作る。

取得元（いずれもログイン不要の公開ページ。2026-12-20 に構造確認）
  東宝     : https://www.toho.co.jp/stage/lineup/json/lineup.json
             「2027年3月9日～28日」（日程確定）「2027年10・11月上演決定」（月）「2027年夏上演決定」（季節）
  e+       : 劇場ごとの会場ページ /sf/venue/<番号>/events（販売登録済みの全公演回）
  劇団四季 : 公式の公演一覧データ（劇場ごとの公演期間）
出力: docs/schedule/index.html, docs/schedule/schedule.json
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import tomllib
import unicodedata
from dataclasses import dataclass, field, asdict
from pathlib import Path

import bot
import ticket_watch as tw

ROOT = Path(__file__).resolve().parent
JST = bot.JST
log = bot.log

SEASON = {"春": (3, 5), "夏": (6, 8), "秋": (9, 11), "冬": (12, 14)}  # 冬は12月〜翌2月


@dataclass
class Run:
    theater: str
    title: str
    start: dt.date
    end: dt.date
    precision: str               # day / month / season / closed
    source: set = field(default_factory=set)
    producer: str = "other"      # shiki / toho / takara / other / closed
    url: str = ""
    note: str = ""
    perfs: int = 0


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "")


def squash(s: str) -> str:
    return re.sub(r"[\s・･\-—_]", "", nfkc(s)).lower()


def month_end(y: int, m: int) -> dt.date:
    y2, m2 = (y + (m - 1) // 12, (m - 1) % 12 + 1)
    nxt = dt.date(y2 + (m2 == 12), m2 % 12 + 1, 1)
    return nxt - dt.timedelta(days=1)


def month_start(y: int, m: int) -> dt.date:
    return dt.date(y + (m - 1) // 12, (m - 1) % 12 + 1, 1)


# ---------------------------------------------------------------- 劇場名の照合
class TheaterIndex:
    def __init__(self, theaters: list[dict]):
        self.items = []
        for t in theaters:
            names = [t["name"], *t.get("aliases", [])]
            self.items.append((t["name"], sorted({squash(n) for n in names}, key=len, reverse=True)))

    def find(self, text: str) -> str | None:
        s = squash(text)
        best = None
        for name, keys in self.items:
            for k in keys:
                if k and k in s and (best is None or len(k) > best[1]):
                    best = (name, len(k))
        return best[0] if best else None


# ---------------------------------------------------------------- 東宝ラインナップ
RE_DAYRANGE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日[^～〜~]*?[～〜~]\s*(?:(\d{4})年)?(?:(\d{1,2})月)?(\d{1,2})日")
RE_DAYLIST = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日((?:[・、]\d{1,2}日)+)")
RE_UNTIL = re.compile(r"[～〜~]\s*(\d{4})年(\d{1,2})月(\d{1,2})日")
RE_MONTH = re.compile(r"(\d{4})年(\d{1,2})((?:[・、]\d{1,2})*)月")
RE_SEASON = re.compile(r"(\d{4})年(春|夏|秋|冬)")


def parse_period(text: str, today: dt.date) -> tuple[dt.date, dt.date, str] | None:
    t = nfkc(text).replace("~", "～")
    if m := RE_DAYRANGE.search(t):
        y, mo, d, y2, mo2, d2 = m.groups()
        a = dt.date(int(y), int(mo), int(d))
        b = dt.date(int(y2 or y), int(mo2 or mo), int(d2))
        if b < a and not y2:          # 「12月19日～1月5日」で年をまたぐ
            b = dt.date(b.year + 1, b.month, b.day)
        return a, b, "day"
    if m := RE_DAYLIST.search(t):
        y, mo, d, rest = m.groups()
        days = [int(d)] + [int(x) for x in re.findall(r"\d{1,2}", rest)]
        return dt.date(int(y), int(mo), min(days)), dt.date(int(y), int(mo), max(days)), "day"
    if "上演中" in t and (m := RE_UNTIL.search(t)):
        y, mo, d = map(int, m.groups())
        return month_start(today.year, today.month), dt.date(y, mo, d), "day"
    if m := RE_SEASON.search(t):
        y, s = int(m.group(1)), m.group(2)
        a, b = SEASON[s]
        return month_start(y, a), month_end(y, b), "season"
    if m := RE_MONTH.search(t):
        y, mo, rest = int(m.group(1)), int(m.group(2)), m.group(3)
        ms = [mo] + [int(x) for x in re.findall(r"\d{1,2}", rest)]
        return month_start(y, min(ms)), month_end(y, max(ms)), "month"
    return None


def parse_toho(items: list[dict], index: TheaterIndex, today: dt.date) -> list[Run]:
    runs = []
    for it in items:
        title = nfkc(it.get("title", "")).strip()
        subs = [tw.strip_tags(x) for x in re.findall(r'works-link-001__subtext">([\s\S]*?)</p>', it.get("html", ""))]
        url = (re.search(r'href="(https?://[^"]+)"[^>]*works-link-001__btn', it.get("html", "")) or [None, ""])[1]
        if not subs:
            continue
        # 「会場A：期間、会場B：期間」形式
        segs = []
        if "：" in subs[0] or ":" in subs[0]:
            for part in re.split(r"[、,]\s*(?=[^、,：:]+[：:])", subs[0]):
                if re.search(r"[：:]", part):
                    v, p = re.split(r"[：:]", part, maxsplit=1)
                    segs.append((v, p))
        else:
            venue_line = next((s for s in subs[1:] if index.find(s)), subs[-1] if len(subs) > 1 else "")
            segs.append((venue_line, subs[0]))
        for venue_text, period in segs:
            theater = index.find(venue_text)
            if not theater:
                continue
            pr = parse_period(period, today)
            if not pr:
                continue
            a, b, prec = pr
            note = next((s for s in subs if s.startswith("一般前売")), "")
            if prec != "day":
                note = (period + (" / " + note if note else "")).strip()
            runs.append(Run(theater, title, a, b, prec, {"東宝"}, "toho", url, note))
    return runs


# ---------------------------------------------------------------- e+ 会場ページ
def eplus_runs(perfs: list[tw.Perf], theater: str, min_perfs: int) -> list[Run]:
    groups: dict[str, list[tw.Perf]] = {}
    for p in perfs:
        groups.setdefault(tw.show_key(p.title) or squash(p.title), []).append(p)
    runs = []
    for k, ps in groups.items():
        ps.sort(key=lambda x: x.date)
        days = {p.date for p in ps}
        title = tw.display_title(ps[0].title)
        musical = "ミュージカル" in nfkc(ps[0].title) or "音楽劇" in nfkc(ps[0].title)
        if len(days) < min_perfs and not musical:
            continue  # 1〜2日だけの催し（コンサート・講演等）は省く
        producer = "takara" if "宝塚" in ps[0].title else "other"
        runs.append(Run(theater, title, ps[0].date, ps[-1].date, "day", {"e+"}, producer, ps[0].url, "", len(ps)))
    return runs


def collect_eplus_venue(f: bot.Fetcher, venue_id: int, max_pages: int) -> list[tw.Perf] | None:
    """取得できなければ None（0件とは区別する）。2ページ目以降の失敗は取れた分だけ返す。"""
    out = []
    for p in range(1, max_pages + 1):
        url = f"https://eplus.jp/sf/venue/{venue_id}/events" + ("" if p == 1 else f"/p{p}")
        body = f.get(url)
        if not body:
            if p == 1:
                return None
            break
        got = tw.parse_eplus_list(body.decode("utf-8", "replace"), require_venue=False, keep_lottery=True)
        out += got
        if len(got) < 50:
            break
    return out


# ---------------------------------------------------------------- 劇団四季
def shiki_runs(stage_list: dict, index: TheaterIndex) -> list[Run]:
    runs = []
    for area in stage_list.get("results", []):
        for s in area.get("stages", []):
            if s.get("geki_grp_code") == "9999" or not s.get("from") or not s.get("to"):
                continue
            theater = index.find(s.get("theater_name", ""))
            if not theater:
                continue
            title = re.sub(r"\s*" + tw.REGION + r"$", "", nfkc(s["koen_name"]).strip())
            url = "https://www.shiki.jp" + s["applause_url"] if s.get("applause_url") else ""
            runs.append(Run(theater, title, dt.datetime.strptime(s["from"], "%Y%m%d").date(),
                            dt.datetime.strptime(s["to"], "%Y%m%d").date(), "day", {"劇団四季"}, "shiki", url))
    uniq = {(r.theater, r.title, r.start): r for r in runs}
    return list(uniq.values())


# ---------------------------------------------------------------- 統合
def merge(runs: list[Run]) -> list[Run]:
    """同じ劇場・同じ作品（照合キーの前方一致）を1本に。日程確定があれば月・季節の予定は捨てる。"""
    by_theater: dict[str, list[Run]] = {}
    for r in runs:
        by_theater.setdefault(r.theater, []).append(r)
    out = []
    for theater, rs in by_theater.items():
        groups: list[list[Run]] = []
        for r in sorted(rs, key=lambda x: (len(tw.show_key(x.title)), x.start)):
            k = tw.show_key(r.title)
            for g in groups:
                gk = tw.show_key(g[0].title)
                near = abs((r.start - g[0].start).days) < 200
                same_name = k and gk and (k.startswith(gk) or gk.startswith(k)) and len(min(k, gk, key=len)) >= 3
                # 名前の表記が違っても、同じ劇場で期間がほぼ一致すれば同一公演
                inter = (min(r.end, g[0].end) - max(r.start, g[0].start)).days + 1
                union = (max(r.end, g[0].end) - min(r.start, g[0].start)).days + 1
                same_dates = r.precision == g[0].precision == "day" and inter > 0 and inter / union >= 0.8
                if (same_name and near) or same_dates:
                    g.append(r)
                    break
            else:
                groups.append([r])
        for g in groups:
            exact = [x for x in g if x.precision == "day"]
            base = exact or g
            pick = min(base, key=lambda x: x.producer == "other")
            m = Run(theater, pick.title, min(x.start for x in base), max(x.end for x in base), pick.precision,
                    set().union(*[x.source for x in g]),
                    next((x.producer for x in g if x.producer != "other"), "other"),
                    next((x.url for x in g if x.url), ""), next((x.note for x in g if x.note), ""),
                    sum(x.perfs for x in g))
            out.append(m)
    return out


# ---------------------------------------------------------------- 出力
def build(cfg: dict, runs: list[Run], today: dt.date, generated: dt.datetime) -> dict:
    sc = cfg["schedule"]
    theaters = sc["theaters"]
    for t in theaters:
        if c := t.get("closed"):
            a, b, label = c
            runs.append(Run(t["name"], label, dt.date.fromisoformat(a), dt.date.fromisoformat(b), "closed",
                            set(), "closed"))
    start = dt.date(today.year, today.month, 1)
    horizon = max([r.end for r in runs if r.precision != "closed"] + [today])
    months = (horizon.year - start.year) * 12 + horizon.month - start.month + 2
    months = max(sc.get("months_min", 12), min(sc.get("months_max", 30), months))
    end = month_start(start.year, start.month + months)
    keep = [r for r in runs if r.end >= start and r.start < end]
    return {
        "generated": generated.isoformat(timespec="minutes"),
        "today": today.isoformat(), "start": start.isoformat(), "end": end.isoformat(),
        "theaters": [{"region": t["region"], "name": t["name"], "size": t.get("size", "M")} for t in theaters],
        "runs": [{"t": r.theater, "title": r.title, "from": r.start.isoformat(), "to": r.end.isoformat(),
                  "p": r.precision, "co": r.producer, "src": sorted(r.source), "url": r.url, "note": r.note,
                  "beyond": r.end >= end}
                 for r in sorted(keep, key=lambda x: (x.theater, x.start))],
    }


def render(data: dict) -> str:
    tpl = (ROOT / "templates" / "schedule.html").read_text("utf-8")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return tpl.replace("/*__DATA__*/null", payload)


def run(cfg: dict, offline: dict | None = None) -> dict:
    now = dt.datetime.now(JST)
    today = now.date()
    index = TheaterIndex(cfg["schedule"]["theaters"])
    runs: list[Run] = []
    if offline is not None:
        runs += parse_toho(offline.get("toho", []), index, today)
        runs += shiki_runs(offline.get("shiki", {}), index)
        for name, perfs in offline.get("eplus", {}).items():
            runs += eplus_runs(perfs, name, 3)
    else:
        f = bot.Fetcher(cfg["fetch"]["delay_sec"])
        body = f.get("https://www.toho.co.jp/stage/lineup/json/lineup.json")
        if body:
            try:
                got = parse_toho(json.loads(body), index, today)
                log(f"東宝: {len(got)}件")
                runs += got
            except Exception as e:
                log(f"東宝: 解析失敗 {e!r}")
        body = f.get("https://www.shiki.jp/api_stage_list", headers=tw.SHIKI_XHR)
        if body:
            got = shiki_runs(json.loads(body), index)
            log(f"劇団四季: {len(got)}件")
            runs += got
        n = 0
        cache_path = ROOT / "state" / "eplus_venues.json"
        cache = json.loads(cache_path.read_text("utf-8")) if cache_path.exists() else {}
        for t in cfg["schedule"]["theaters"]:
            if not t.get("eplus"):
                continue
            key = str(t["eplus"])
            perfs = collect_eplus_venue(f, t["eplus"], cfg["schedule"].get("eplus_max_pages", 4))
            if perfs is None:
                c = cache.get(key)
                if c and (today - dt.date.fromisoformat(c["date"])).days <= 7:
                    perfs = [tw.Perf(x["title"], dt.date.fromisoformat(x["d"]), x["time"], "", x["st"], "e+", x["url"])
                             for x in c["perfs"]]
                    log(f"  e+ {t['name']}: 取得失敗のため {c['date']} 時点のデータを使用")
                else:
                    perfs = []
            else:
                cache[key] = {"date": today.isoformat(), "perfs": [
                    {"title": p.title, "d": p.date.isoformat(), "time": p.time, "st": p.status, "url": p.url} for p in perfs]}
            got = eplus_runs(perfs, t["name"], 3)
            n += len(got)
            log(f"  e+ {t['name']}: {len(perfs)}公演回 → {len(got)}作品")
            runs += got
        log(f"e+: {n}作品")
        cache_path.parent.mkdir(exist_ok=True)
        cache_path.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
    data = build(cfg, merge(runs), today, now)
    out = ROOT / "docs" / "schedule"
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(render(data), "utf-8")
    (out / "schedule.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    log(f"出力: {len(data['runs'])}本 / {len(data['theaters'])}劇場 / {data['start']}〜{data['end']}")
    return data


def main():
    cfg = tomllib.loads((ROOT / "config.toml").read_text("utf-8"))
    run(cfg)


if __name__ == "__main__":
    main()
