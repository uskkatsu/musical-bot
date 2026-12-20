#!/usr/bin/env python3
"""
主要ミュージカル 向こう1週間の販売状況（あり／わずか／なし）

取得元（2026-12-20 に各サイトの公開ページ構造を確認済み・ログイン不要）
  e+       : /sf/play/musical の一覧（公演回ごと: 受付中／予定枚数終了／受付前）
  ローチケ : 作品ページ → 購入前ページに埋め込まれた JSON（公演回ごと: 発売中／予定枚数終了／受付終了）
  ぴあ     : 作品ページ → ticketInformation（公演回×席種: 発売中／残りわずか／予定枚数終了）
  劇団四季 : 公式スケジュールのカレンダーJSON（公演回ごと 6段階: 十分な余裕〜売り切れ）
  東宝ナビザーブは robots.txt で予約システム全体が取得禁止のため対象外（東宝作品はプレイガイド経由で拾う）

出力: docs/tickets/index.html（GitHub Pages 用の一覧表）、docs/tickets/latest.json、
      設定した曜日には X / Bluesky に要約を投稿。
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import tomllib
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

import bot  # Fetcher, x_weight, post_to_x, post_to_bluesky, log, JST

ROOT = Path(__file__).resolve().parent
JST = bot.JST
log = bot.log

# 状態の強さ（同じ公演回で複数の取得元があれば強い方を採用）
RANK = {"avail": 4, "few": 3, "soldout": 2, "closed": 1, "before": 0}
MARK = {"avail": "○", "few": "△", "soldout": "×", "closed": "－", "before": "前"}
LABEL = {"avail": "あり", "few": "わずか", "soldout": "なし", "closed": "販売終了", "before": "発売前"}


@dataclass
class Perf:
    title: str
    date: dt.date
    time: str          # "13:00"
    venue: str
    status: str        # RANK のキー
    source: str        # "e+" 等
    url: str


@dataclass
class Show:
    key: str
    title: str
    venue: str
    url: str
    perfs: dict = field(default_factory=dict)  # (date, time) -> (status, {sources})


# ---------------------------------------------------------------- 共通
def strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


REGION = r"(東京|大阪|名古屋|横浜|福岡|京都|札幌|仙台|広島|舞浜|全国|静岡|兵庫|愛知|神戸)"


OPEN, CLOSE = "『「“〈《", "』」”〉》"
RE_BRACKET = re.compile(r"[『「“〈《](.+?)[』」”〉》]")


def show_key(title: str) -> str:
    """取得元ごとに表記が違う作品名をそろえる照合キー。"""
    t = unicodedata.normalize("NFKC", title)
    m = RE_BRACKET.search(t)
    if m:
        t = m.group(1)
    t = re.sub(r"<[^>]*>|＜[^＞]*＞|【[^】]*】|\([^)]*\)|（[^）]*）", "", t)
    t = re.sub(r"劇団四季|ミュージカル|" + REGION + r"(公演)?$", "", t.strip())
    t = re.sub(r"\s" + REGION + r"(公演)?\b", "", t)
    return re.sub(r"[\s・･\-—~～!！?？:：&＆]", "", t).lower()


def display_title(title: str) -> str:
    t = unicodedata.normalize("NFKC", title).strip()
    m = RE_BRACKET.search(t)
    if m:
        t = m.group(1)
    else:
        t = re.sub(r"<[^>]*>", "", t)
        t = re.sub(r"^(劇団四季\s*)?(ブロードウェイ)?ミュージカル\s+", lambda x: x.group(2) or "", t)
        t = t.replace("劇団四季", "").strip()
    t = re.sub(r"\s" + REGION + r"(公演)?$", "", t.strip())
    return t.replace("･", "・").strip()


def in_window(d: dt.date, start: dt.date, days: int) -> bool:
    return start <= d < start + dt.timedelta(days=days)


# ---------------------------------------------------------------- e+
EPLUS_STATUS = {"accepting": "avail", "end": "soldout", "before": "before"}


EPLUS_TEXT = {"受付中": "avail", "予定枚数終了": "soldout", "受付終了": "closed", "受付前": "before", "発売前": "before"}


def eplus_status(cls: str, text: str) -> str:
    """表示文言を優先（クラスが accepting のまま「予定枚数終了」と表示される例がある）。"""
    t = (text or "").strip()
    return next((v for k, v in EPLUS_TEXT.items() if k in t), EPLUS_STATUS[cls])


def parse_eplus_list(page: str, require_venue: bool = True, keep_lottery: bool = False) -> list[Perf]:
    out = []
    for m in re.finditer(r'<a class="ticket-item[^"]*" href="([^"]+)">([\s\S]*?)</a>', page):
        href, body = m.groups()
        g = lambda cls: (re.search(rf'class="{cls}"[^>]*>([\s\S]*?)</(?:span|p|div|h3)>', body) or [None, ""])[1]
        yyyy = strip_tags(g("ticket-item__yyyy")).rstrip("/")
        mmdd = re.match(r"(\d+)/(\d+)", strip_tags(g("ticket-item__mmdd")))
        st = re.search(r"ticket-status__item--(accepting|end|before)[^>]*>([^<]*)<", body)
        title_raw = re.search(r'<h3 class="ticket-item__title">([\s\S]*?)</h3>', body)
        if not (yyyy and mmdd and st and title_raw):
            continue
        label = re.search(r'<span class="label-ticket">([^<]*)</span>', title_raw.group(1))
        if label and "抽選" in label.group(1) and not keep_lottery:
            continue  # 抽選受付中は「今買える」ではないため除外
        title = strip_tags(re.sub(r'<span class="label-ticket">[^<]*</span>', "", title_raw.group(1)))
        venue = strip_tags(re.search(r'ticket-item__venue">([\s\S]*?)</div>', body).group(1)) if "ticket-item__venue" in body else ""
        if not venue and require_venue:
            continue  # 配信（Streaming+）は会場なし
        tm = re.search(r"開演[：:]\s*(\d{1,2}:\d{2})", body)
        out.append(Perf(title, dt.date(int(yyyy), int(mmdd.group(1)), int(mmdd.group(2))),
                        tm.group(1) if tm else "", re.sub(r"（[^）]*）$", "", venue), eplus_status(st.group(1), st.group(2)),
                        "e+", urllib.parse.urljoin("https://eplus.jp", html.unescape(href))))
    return out


def collect_eplus(f: bot.Fetcher, start: dt.date, days: int, max_pages: int) -> list[Perf]:
    res: list[Perf] = []
    for p in range(1, max_pages + 1):
        url = "https://eplus.jp/sf/play/musical" + ("" if p == 1 else f"/p{p}")
        body = f.get(url)
        if not body:
            break
        perfs = parse_eplus_list(body.decode("utf-8", "replace"))
        if not perfs:
            break
        res += [x for x in perfs if in_window(x.date, start, days)]
        if min(x.date for x in perfs) >= start + dt.timedelta(days=days):
            break
        if max(x.date for x in perfs) >= start + dt.timedelta(days=days):
            break
    return res


# ---------------------------------------------------------------- ローチケ
LTIKE_STATUS = {"発売中": "avail", "予定枚数終了": "soldout", "受付終了": "closed", "受付前": "before", "発売前": "before"}


def parse_ltike_mids(page: str, keywords: tuple[str, ...] = ()) -> list[str]:
    """作品ページの mid。keywords を渡すとリンク文言にそれを含むものだけ。"""
    if not keywords:
        return list(dict.fromkeys(re.findall(r"mevent/\?mid=(\d+)", page)))
    out = []
    for mid, text in re.findall(r'<a[^>]+mevent/\?mid=(\d+)[^>]*>([\s\S]*?)</a>', page):
        if any(k in strip_tags(text) for k in keywords):
            out.append(mid)
    return list(dict.fromkeys(out))


def parse_ltike_order_links(page: str) -> list[str]:
    seen, out = set(), []
    for h in re.findall(r'href="(/order/\?gLcode=[^"]+)"', page):
        u = html.unescape(h)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(u).query, keep_blank_values=True))
        k = (q.get("gLcode"), q.get("gScheduleNo"), q.get("gEntryMthd"))
        if k in seen:
            continue
        seen.add(k)
        out.append("https://l-tike.com" + u)
    return out


def parse_ltike_order(page: str, url: str) -> list[Perf]:
    m = re.search(r'<script type="application/json" id="form-data">\s*([\s\S]*?)\s*</script>', page)
    if not m:
        return []
    try:
        j = json.loads(m.group(1))
    except json.JSONDecodeError:
        return []
    out = []
    for day in (j.get("pfInfoListBean") or {}).get("pfInfoDetailListBeanList") or []:
        d = dt.datetime.strptime(day["pfDateYYYYMMDD"], "%Y%m%d").date()
        for p in day.get("pfInfoDetailList") or []:
            st = LTIKE_STATUS.get(p.get("entryStatusName", ""))
            if st is None:
                continue
            out.append(Perf(day.get("pfTitle") or j.get("evName", ""), d, p.get("curtainTime", ""),
                            day.get("venueName", ""), st, "ローチケ", url))
    return out


def collect_ltike(f: bot.Fetcher, start: dt.date, days: int, extra_mids: list[str], max_events: int,
                  max_orders: int) -> list[Perf]:
    mids = list(extra_mids)
    # /musical/ 特集は robots.txt で取得禁止のため、演劇トップからミュージカル作品のリンクを拾う
    body = f.get("https://l-tike.com/play/")
    if body:
        mids += parse_ltike_mids(body.decode("utf-8", "replace"), ("ミュージカル", "劇団四季", "宝塚"))
    res: list[Perf] = []
    for mid in list(dict.fromkeys(mids))[:max_events]:
        ev = f.get(f"https://l-tike.com/play/mevent/?mid={mid}")
        if not ev:
            continue
        for u in parse_ltike_order_links(ev.decode("utf-8", "replace"))[:max_orders]:
            body = f.get(u)
            if body:
                res += [x for x in parse_ltike_order(body.decode("utf-8", "replace"), u) if in_window(x.date, start, days)]
    return res


# ---------------------------------------------------------------- ぴあ
PIA_STATUS = {"発売中": "avail", "残りわずか": "few", "予定枚数終了": "soldout", "受付終了": "closed",
              "販売終了": "closed", "発売前": "before", "受付前": "before"}


def parse_pia_bundles(page: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r"eventBundleCd=(b\d+)", page)))


def parse_pia_event(page: str, start: dt.date, days: int) -> list[str]:
    """販売期間中で、期間が対象週にかかる ticketInformation の URL。"""
    out = []
    end_w = start + dt.timedelta(days=days)
    for m in re.finditer(r'<a href="(https://t\.pia\.jp/pia/ticketInformation\.do\?[^"]+)"[^>]*ticketSalesCard-2024__link[^>]*>([\s\S]*?)</a>', page):
        url, body = html.unescape(m.group(1)), m.group(2)
        if "販売期間中" not in body:
            continue
        ds = re.findall(r'datetime="(\d{4}-\d{2}-\d{2})', body)
        if ds:
            s = dt.date.fromisoformat(ds[0])
            e = dt.date.fromisoformat(ds[-1])
            if e < start or s >= end_w:
                continue
        out.append(url)
    return list(dict.fromkeys(out))


def parse_pia_ticketinfo(page: str, url: str) -> list[Perf]:
    t = re.search(r"<title>([\s\S]*?)</title>", page)
    title = re.split(r"\s*\|\s*", strip_tags(t.group(1)))[0] if t else ""
    title = re.sub(r"\s*(一般発売|先行.*|プレリザーブ.*)$", "", title)
    out = []
    for sec in page.split('class="Y15-regular-section"')[1:]:
        dm = re.search(r"Y15-event-date[^>]*>([\s\S]*?)</dt>", sec)
        tm = re.search(r"Y15-event-time[^>]*>([\s\S]*?)</dd>", sec)
        pm = re.search(r"Y15-event-site-place[^>]*>([\s\S]*?)</p>", sec)
        d = re.search(r"(\d{4})/(\d{1,2})/(\d{1,2})", strip_tags(dm.group(1)) if dm else "")
        if not d:
            continue
        icons = [strip_tags(x) for x in re.findall(r'ticketSelect__icon[^"]*">([^<]*)<', sec)]
        sts = [PIA_STATUS[i] for i in icons if i in PIA_STATUS]
        if not sts:
            continue
        best = max(sts, key=RANK.get)
        time_ = re.search(r"(\d{1,2}:\d{2})", strip_tags(tm.group(1)) if tm else "")
        venue = re.sub(r"^会場[：:]\s*|\s*\([^)]*\)$", "", strip_tags(pm.group(1)) if pm else "")
        out.append(Perf(title, dt.date(*map(int, d.groups())), time_.group(1) if time_ else "", venue, best, "ぴあ", url))
    return out


def collect_pia(f: bot.Fetcher, start: dt.date, days: int, extra: list[str], max_events: int) -> list[Perf]:
    bundles = list(extra)
    body = f.get("https://t.pia.jp/stage/musical/")
    if body:
        bundles += parse_pia_bundles(body.decode("utf-8", "replace"))
    res: list[Perf] = []
    for b in list(dict.fromkeys(bundles))[:max_events]:
        ev = f.get(f"https://t.pia.jp/pia/event/event.do?eventBundleCd={b}")
        if not ev:
            continue
        for u in parse_pia_event(ev.decode("utf-8", "replace"), start, days)[:6]:
            body = f.get(u)
            if body:
                res += [x for x in parse_pia_ticketinfo(body.decode("utf-8", "replace"), u) if in_window(x.date, start, days)]
    return res


# ---------------------------------------------------------------- 劇団四季
SHIKI_STATUS = {"sufficient": "avail", "seat": "avail", "unsoldSeat": "avail", "justRest": "few",
                "wheelchair": "soldout", "soldOut": "soldout"}
SHIKI_XHR = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"}


def parse_shiki_stages(data: dict, start: dt.date, days: int) -> list[dict]:
    out, seen = [], set()
    end_w = start + dt.timedelta(days=days)
    for area in data.get("results", []):
        for s in area.get("stages", []):
            if s.get("geki_grp_code") == "9999":
                continue  # 全国ツアーは別画面のため対象外
            k = (s["enmoku_id"], s["geki_grp_code"])
            if k in seen:
                continue
            fr, to = s.get("from") or "", s.get("to") or ""
            if fr and to and (dt.datetime.strptime(to, "%Y%m%d").date() < start
                              or dt.datetime.strptime(fr, "%Y%m%d").date() >= end_w):
                continue
            seen.add(k)
            out.append(s)
    return out


def parse_shiki_calendar(data: dict, stage: dict) -> list[Perf]:
    url = f"https://www.shiki.jp/stage_schedule/?aj=0&rid={stage['enmoku_id']}&ggc={stage['geki_grp_code']}"
    venue = re.sub(r"（.*?）$", "", unicodedata.normalize("NFKC", stage.get("theater_name", "")))
    out = []
    for d in data.get("results", {}).get("calendar", []):
        if d.get("suspend_flg") == "1":
            continue
        day = dt.datetime.strptime(d["koen_day"], "%Y%m%d").date()
        for k in ("mor", "aft"):
            p = d.get(k) or {}
            if p.get("status") != "1":  # 0=公演なし 2=貸切
                continue
            st = SHIKI_STATUS.get(p.get("seat_rest", ""))
            if st:
                out.append(Perf("劇団四季『" + stage["koen_name"] + "』", day, p.get("time", ""), venue, st, "劇団四季", url))
    return out


def collect_shiki(f: bot.Fetcher, start: dt.date, days: int) -> list[Perf]:
    body = f.get("https://www.shiki.jp/api_stage_list", headers=SHIKI_XHR)
    if not body:
        return []
    stages = parse_shiki_stages(json.loads(body), start, days)
    months = sorted({(start + dt.timedelta(days=i)).strftime("%Y%m") for i in range(days)})
    res: list[Perf] = []
    for s in stages:
        for ym in months:
            u = ("https://www.shiki.jp/api_stage_schedule/calendar?"
                 f"repertoire_id={s['enmoku_id']}&geki_grp_code={s['geki_grp_code']}&target_ym={ym}")
            b = f.get(u, headers=SHIKI_XHR)
            if b:
                try:
                    res += [x for x in parse_shiki_calendar(json.loads(b), s) if in_window(x.date, start, days)]
                except (json.JSONDecodeError, KeyError) as e:
                    log(f"  [四季] 解析失敗 {u}: {e}")
    return res


# ---------------------------------------------------------------- 劇場リスト・スケジュールとの連動
def key_match(a: str, b: str) -> bool:
    if not a or not b:
        return False
    n = min(len(a), len(b), 6)
    return a == b or (n >= 3 and (a.startswith(b[:n]) or b.startswith(a[:n]) or a in b or b in a))


def load_week_from_schedule(cfg: dict, start: dt.date, days: int) -> tuple[list[Perf], list[dict], list[str]]:
    """スケジュール処理が保存した e+ 劇場別の公演回（当日取得分）と、今週上演中のミュージカル（schedule.json）。"""
    end = start + dt.timedelta(days=days)
    perfs: list[Perf] = []
    names = {str(t.get("eplus")): t["name"] for t in cfg["schedule"]["theaters"] if t.get("eplus")}
    cache_p = ROOT / "state" / "eplus_venues.json"
    cache = json.loads(cache_p.read_text("utf-8")) if cache_p.exists() else {}
    for vid, c in cache.items():
        if vid not in names or (start - dt.date.fromisoformat(c["date"])).days > 1:
            continue
        for x in c["perfs"]:
            d = dt.date.fromisoformat(x["d"])
            if start <= d < end and not x.get("lot"):
                perfs.append(Perf(x["title"], d, x["time"], names[vid], x["st"], "e+", x["url"]))
    sch_p = ROOT / "docs" / "schedule" / "schedule.json"
    runs = []
    if sch_p.exists():
        sch = json.loads(sch_p.read_text("utf-8"))
        skip = tuple(x.lower() for x in cfg["tickets"].get("exclude_titles", []))
        runs = [r for r in sch["runs"] if r["p"] != "closed" and r["genre"] not in ("コンサート", "演芸", "スポーツ・イベント")
                and not any(x in unicodedata.normalize("NFKC", r["title"]).lower() for x in skip)
                and dt.date.fromisoformat(r["from"]) < end and dt.date.fromisoformat(r["to"]) >= start]
    order = [t["name"] for t in cfg["schedule"]["theaters"]]
    return perfs, runs, order


def restrict_to_theaters(perfs: list[Perf], runs: list[dict], cfg: dict) -> list[Perf]:
    """主要劇場リストの劇場で、その週に上演中のミュージカルに当たる公演回だけ残す。"""
    import schedule as sc
    index = sc.TheaterIndex(cfg["schedule"]["theaters"])
    by_th: dict[str, list[str]] = {}
    for r in runs:
        by_th.setdefault(r["t"], []).append(show_key(r["title"]))
    out = []
    for p in perfs:
        th = p.venue if p.venue in by_th else index.find(p.venue)
        if not th:
            continue
        k = show_key(p.title)
        if any(key_match(k, rk) for rk in by_th.get(th, [])):
            p.venue = th
            out.append(p)
    return out


# ---------------------------------------------------------------- 集約
def aggregate(perfs: list[Perf], watch: list[str], always_sources: set[str],
              exclude: tuple[str, ...] = ()) -> list[Show]:
    watch_keys = [show_key(w) for w in watch]
    if exclude:
        perfs = [p for p in perfs if not any(x.lower() in unicodedata.normalize("NFKC", p.title).lower() for x in exclude)]
    # 1) 照合キーの統合: 「ラ・カージュ・オ・フォール」と「…籠の中の道化たち」のように一方が他方を含めば同一作品
    keys = sorted({show_key(p.title) for p in perfs if show_key(p.title)}, key=len)
    canon: dict[str, str] = {}
    for k in keys:
        canon[k] = next((c for c in canon.values() if len(c) >= 4 and k.startswith(c)), k)
    # 2) 主要作品の判定（どれか1つの取得元で該当すれば作品ごと採用）
    major = {canon[show_key(p.title)] for p in perfs if show_key(p.title) and (
        p.source in always_sources or any(w and (w in show_key(p.title) or show_key(p.title) in w) for w in watch_keys))}
    shows: dict[str, Show] = {}
    for p in perfs:
        k0 = show_key(p.title)
        if not k0 or canon[k0] not in major:
            continue
        k = canon[k0]
        s = shows.setdefault(k, Show(k, display_title(p.title), p.venue, p.url))
        cur = s.perfs.get((p.date, p.time))
        if cur is None or RANK[p.status] > RANK[cur[0]]:
            s.perfs[(p.date, p.time)] = (p.status, (cur[1] if cur else set()) | {p.source})
        else:
            cur[1].add(p.source)
    return sorted(shows.values(), key=lambda s: (-sum(v[0] in ("avail", "few") for v in s.perfs.values()), s.title))


# ---------------------------------------------------------------- 出力
def day_marks(show: Show) -> list[tuple[dt.date, str]]:
    by_day: dict[dt.date, list[str]] = {}
    for (d, t), (st, _) in sorted(show.perfs.items()):
        by_day.setdefault(d, []).append(MARK[st])
    return [(d, "".join(v)) for d, v in sorted(by_day.items())]


def build_post(shows: list[Show], start: dt.date, days: int, limit_weight: int | None, limit_chars: int | None,
               url: str = "") -> str:
    end = start + dt.timedelta(days=days - 1)
    head = f"【ミュージカル販売状況 {start.month}/{start.day}〜{end.month}/{end.day}】"
    foot = "○あり△わずか×なし（各プレイガイド・公式の取扱分）" + (f"\n{url}" if url else "")
    lines: list[str] = []
    for s in shows:
        marks = [m for _, m in day_marks(s)]
        if not any(c in "○△" for m in marks for c in m):
            continue
        name = s.title if len(s.title) <= 14 else s.title[:13] + "…"
        ln = f"{name} " + " ".join(f"{d.day}{m}" for d, m in day_marks(s))
        trial = "\n".join([head, *lines, ln, foot])
        if (limit_weight and bot.x_weight(trial) > limit_weight) or (limit_chars and len(trial) > limit_chars):
            continue
        lines.append(ln)
    return "\n".join([head, *lines, foot]) if lines else ""


def genre_tag(s) -> str:
    g = getattr(s, "genre", "ミュージカル")
    return "" if g == "ミュージカル" else f' <span class="g">［{html.escape(g)}］</span>'


def render_html(shows: list[Show], start: dt.date, days: int, generated: dt.datetime) -> str:
    dates = [start + dt.timedelta(days=i) for i in range(days)]
    order = ["e+", "ローチケ", "ぴあ", "劇団四季"]
    got = {src for s in shows for _, srcs in s.perfs.values() for src in srcs}
    used = [{"ぴあ": "チケットぴあ", "劇団四季": "劇団四季公式"}.get(x, x) for x in order if x in got]
    wd = "月火水木金土日"
    th = "".join(f"<th>{d.month}/{d.day}<br>({wd[d.weekday()]})</th>" for d in dates)
    rows = []
    for s in shows:
        cells = []
        if not s.perfs:
            rows.append(f'<tr><th class="show"><a href="{html.escape(s.url)}" rel="nofollow">{html.escape(s.title)}</a>'
                        f'<small>{html.escape(s.venue)}{genre_tag(s)}</small></th><td class="unk" colspan="{days}">'
                        "上演中・プレイガイドの公開ページに販売状況なし（公式・劇場で確認）</td></tr>")
            continue
        for d in dates:
            ps = sorted((t, st, src) for (dd, t), (st, src) in s.perfs.items() if dd == d)
            if not ps:
                cells.append(f'<td class="none" data-d="{d.month}/{d.day}({wd[d.weekday()]})"></td>')
                continue
            inner = "<br>".join(f'<span class="{st}" title="{"・".join(sorted(src))}">{html.escape(t)} {MARK[st]}</span>'
                                for t, st, src in ps)
            cells.append(f'<td data-d="{d.month}/{d.day}({wd[d.weekday()]})">{inner}</td>')
        rows.append(f'<tr><th class="show"><a href="{html.escape(s.url)}" rel="nofollow">{html.escape(s.title)}</a>'
                    f'<small>{html.escape(s.venue)}{genre_tag(s)}</small></th>{"".join(cells)}</tr>')
    return f"""<!DOCTYPE html>
<html lang="ja"><head><meta charset="utf-8"><meta name="robots" content="noindex,nofollow,noarchive"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>KTKS｜向こう1週間の販売状況</title>
<style>
body{{font-family:system-ui,"Hiragino Sans","Noto Sans JP",sans-serif;margin:16px;color:#1a1a1a}}
h1{{font-size:1.2rem}} .note{{font-size:.8rem;color:#555}}
.wrap{{overflow-x:auto}} table{{border-collapse:collapse;font-size:.85rem;min-width:760px}}
th,td{{border:1px solid #ddd;padding:4px 6px;text-align:center;vertical-align:top;white-space:nowrap}}
th.show{{text-align:left;position:sticky;left:0;background:#fff}} th.show small{{display:block;color:#777;font-weight:normal}}
.avail{{color:#0a7d32;font-weight:bold}} .few{{color:#b26a00;font-weight:bold}} .soldout{{color:#b00020}}
.closed,.before{{color:#888}} td.none{{background:#f6f6f6}} td.unk{{color:#777;background:#fafafa;text-align:left}} .g{{color:#8a7f70}}
.brand{{display:inline-block;background:#c8102e;color:#fff;font-weight:800;letter-spacing:.12em;padding:0 8px;margin-right:6px;border-radius:3px}}
@media (max-width:640px){{
 body{{margin:10px}} h1{{font-size:1.05rem}} .note{{font-size:.75rem}}
 table,tbody,tr,th,td{{display:block}} table{{min-width:0;width:100%;border:0}}
 tr:first-child{{display:none}}
 tr{{display:grid;grid-template-columns:repeat(7,1fr);border:1px solid #ddd;border-radius:8px;margin:0 0 10px;overflow:hidden}}
 th.show{{grid-column:1/-1;position:static;border:0;border-bottom:1px solid #eee;padding:8px 10px;white-space:normal;font-size:.9rem}}
 td{{border:0;border-right:1px solid #f0f0f0;padding:4px 1px 6px;font-size:.7rem;white-space:normal;line-height:1.35;min-height:44px}}
 td:last-child{{border-right:0}}
 td::before{{content:attr(data-d);display:block;color:#888;font-size:.62rem;margin-bottom:2px}}
 td.unk{{grid-column:1/-1;min-height:0;padding:8px 10px;font-size:.75rem}} td.unk::before{{content:none}}
}}
</style></head><body>
<h1><span class="brand">KTKS</span> 向こう1週間の販売状況</h1>
<p class="note">東名阪の主要劇場で今週上演中の舞台（劇場順。ミュージカル以外は［種別］付き、コンサート等は除外）。<a href="../schedule/">長期スケジュール</a>・<a href="../actors/">俳優別</a><br>○あり △残りわずか ×その取扱先の予定枚数終了 －販売終了（当日券は劇場へ） 前＝発売前　／ 更新: {generated:%Y-%m-%d %H:%M} JST</p>
<div class="wrap"><table><tr><th>作品</th>{th}</tr>
{chr(10).join(rows)}
</table></div>
<p class="note">{"・".join(used) or "各社"}の公開ページに表示された販売状況を集計したものです。
各社の取扱分の状況で、劇場全体の残席を示すものではありません。同じ回で表示が異なる場合は「あり」側を採用しています。
購入・最新状況は各公式ページでご確認ください。</p>
</body></html>"""


# ---------------------------------------------------------------- メイン
def run(cfg: dict, dry_run: bool, offline_perfs: list[Perf] | None = None, out_dir: Path | None = None) -> dict:
    tc = cfg["tickets"]
    now = dt.datetime.now(JST)
    start = now.date()
    days = tc["days"]
    week_perfs, week_runs, order = load_week_from_schedule(cfg, start, days)
    if offline_perfs is not None:
        perfs = offline_perfs
    else:
        f = bot.Fetcher(cfg["fetch"]["delay_sec"])
        perfs = list(week_perfs)
        log(f"e+（劇場別・スケジュール処理の取得分）: {len(week_perfs)}公演回")
        for name, fn in [
            ("ぴあ", lambda: collect_pia(f, start, days, tc.get("pia_bundles", []), tc["max_events"])),
            ("劇団四季", lambda: collect_shiki(f, start, days)),
        ]:
            if not tc["sources"].get(name, True):
                continue
            try:
                got = fn()
                log(f"{name}: {len(got)}公演回")
                perfs += got
            except Exception as e:  # 1社の仕様変更で全体を止めない
                log(f"{name}: 取得失敗 {e!r}")
    if week_runs:
        perfs = restrict_to_theaters(perfs, week_runs, cfg)
        log(f"主要劇場・上演中ミュージカルに該当: {len(perfs)}公演回")
    shows = aggregate(perfs, [], {"e+", "ぴあ", "劇団四季"}, tuple(tc.get("exclude_titles", [])))
    # 販売状況が取れなかった上演中の作品も行として出す
    for r in week_runs:
        rk = show_key(r["title"])
        if not any(s.venue == r["t"] and key_match(s.key, rk) for s in shows):
            shows.append(Show(rk, display_title(r["title"]), r["t"], r.get("url") or ""))
    for s in shows:
        r = next((r for r in week_runs if r["t"] == s.venue and key_match(s.key, show_key(r["title"]))), None)
        s.genre = r["genre"] if r else "ミュージカル"
    rank = {n: i for i, n in enumerate(order)}
    shows.sort(key=lambda s: (rank.get(s.venue, 999), not s.perfs, s.title))

    out_dir = out_dir or ROOT / "docs" / "tickets"     # テストでは一時フォルダを渡し、公開ページを上書きしない
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "index.html").write_text(render_html(shows, start, days, now), "utf-8")
    (out_dir / "latest.json").write_text(json.dumps({
        "generated": now.isoformat(), "start": start.isoformat(), "days": days,
        "shows": [{"title": s.title, "venue": s.venue, "url": s.url, "perfs": [
            {"date": d.isoformat(), "time": t, "status": st, "sources": sorted(src)}
            for (d, t), (st, src) in sorted(s.perfs.items())]} for s in shows]}, ensure_ascii=False, indent=1), "utf-8")

    page_url = tc.get("page_url", "")
    x_text = build_post(shows, start, days, 280, None, "")          # X は URL なし（料金対策）
    b_text = build_post(shows, start, days, None, 300, "")
    result = {"shows": len(shows), "perfs": len(perfs), "x_text": x_text, "bsky_text": b_text}
    print("===== X =====\n" + x_text + f"\n(weight {bot.x_weight(x_text)}/280)")
    print("===== Bluesky =====\n" + b_text)

    post_today = now.weekday() in tc["post_weekdays"]
    if not dry_run and post_today and x_text:
        if cfg["x"]["enabled"] and tc.get("post_x", True):
            st = bot.load_state()
            month = now.strftime("%Y-%m")
            if st["x_posts"].get(month, 0) < cfg["x"]["monthly_cap"]:
                result["x_id"] = bot.post_to_x(x_text)
                st["x_posts"][month] = st["x_posts"].get(month, 0) + 1
                bot.save_state(st)
        if cfg["bluesky"]["enabled"] and tc.get("post_bluesky", True):
            facets = []
            if page_url:
                b_text = b_text + "\n一覧"
                if len(b_text) <= 300:
                    s = len(b_text.encode()) - len("一覧".encode())
                    facets = [{"index": {"byteStart": s, "byteEnd": len(b_text.encode())},
                               "features": [{"$type": "app.bsky.richtext.facet#link", "uri": page_url}]}]
            result["bsky_uri"] = bot.post_to_bluesky(b_text, facets)
    return result


def main():
    import argparse
    ap = argparse.ArgumentParser(description="主要ミュージカル 向こう1週間の販売状況")
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    cfg = tomllib.loads(Path(a.config).read_text("utf-8"))
    run(cfg, a.dry_run or os.environ.get("DRY_RUN", "1") == "1")


if __name__ == "__main__":
    main()
