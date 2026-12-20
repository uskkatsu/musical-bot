#!/usr/bin/env python3
"""
主要劇場の長期上演スケジュール（劇場ごとの横バー表示）を作る。

取得元（いずれもログイン不要の公開ページ。2026-12-20 に構造確認）
  東宝     : https://www.toho.co.jp/stage/lineup/json/lineup.json
             「2027年3月9日～28日」「2027年10・11月上演決定」「2027年夏上演決定」
  宝塚歌劇 : https://kageki.hankyu.co.jp/revue/index.html と other.html（主な出演者つき）
  松竹     : https://www.shochiku.co.jp/play/schedules/（歌舞伎・演劇・ミュージカルの別つき）
  劇団四季 : 公式の公演一覧データ
  e+       : 劇場ごとの会場ページ /sf/venue/<番号>/events（販売登録済みの全公演回）
             と /sf/play/musical（ミュージカルかどうかの判定に使用）
ミュージカル以外の公演（歌舞伎・演劇・コンサート等）も捨てずに灰色で種別つき表示する。
出力: docs/schedule/index.html, docs/schedule/schedule.json
"""
from __future__ import annotations

import datetime as dt
import html as htmlmod
import json
import re
import time
import tomllib
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

import bot
import ticket_watch as tw

ROOT = Path(__file__).resolve().parent
JST = bot.JST
log = bot.log

SEASON = {"春": (3, 5), "夏": (6, 8), "秋": (9, 11), "冬": (12, 14)}  # 冬は12月〜翌2月
MUSICAL = "ミュージカル"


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
    genre: str = ""              # "ミュージカル" / 歌舞伎 / 演劇・その他 / コンサート / … / ""=未判定
    cast: list = field(default_factory=list)


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "")


def squash(s: str) -> str:
    return re.sub(r"[\s・･\-—_]", "", nfkc(s)).lower()


def month_start(y: int, m: int) -> dt.date:
    return dt.date(y + (m - 1) // 12, (m - 1) % 12 + 1, 1)


def month_end(y: int, m: int) -> dt.date:
    return month_start(y, m + 1) - dt.timedelta(days=1)


def html_lines(page: str) -> list[str]:
    t = re.sub(r"<!--.*?-->", "", page, flags=re.S)
    t = re.sub(r"\s+", " ", t)              # HTML 内の改行は区切りではない
    t = re.sub(r"<(br|/p|/h\d|/div|/li|/strong|/section|/a|/dt|/dd|/th|/td|/tr)\b[^>]*>", "\n", t, flags=re.I)
    t = htmlmod.unescape(re.sub(r"<[^>]+>", " ", t))
    return [re.sub(r"\s+", " ", nfkc(x)).strip() for x in t.split("\n") if x.strip()]


# ---------------------------------------------------------------- ジャンル判定
GENRE_WORDS = [
    ("歌舞伎", ("歌舞伎",)),
    ("コンサート", ("コンサート", "concert", "live", "ライブ", "リサイタル", "ファンミーティング", "fan meeting", "fan-con")),
    ("バレエ・ダンス", ("バレエ", "ballet", "ダンス", "dance")),
    ("演芸", ("落語", "寄席", "講談", "漫才", "独演会")),
    ("朗読劇", ("朗読",)),
    ("オペラ", ("オペラ", "opera")),
]


def classify(title: str, musical_keys: set[str], watch_keys: list[str]) -> str:
    t = nfkc(title).lower()
    k = tw.show_key(title)
    if any(w in t for w in ("ミュージカル", "音楽劇", "musical")):
        return MUSICAL
    if k and (k in musical_keys or any(w and len(w) >= 3 and (w in k or k in w) for w in watch_keys)):
        return MUSICAL
    for g, words in GENRE_WORDS:
        if any(w in t for w in words):
            return g
    return "演劇・その他"


# ---------------------------------------------------------------- 劇場名の照合
REGION_HINT = [      # 地方を先に判定（「東京建物 Brillia HALL 箕面」のような名前があるため）
    ("大阪", r"大阪|梅田|難波|なんば|兵庫|神戸|西宮|尼崎|京都|堺|箕面|吹田|豊中|枚方"),
    ("名古屋", r"名古屋|愛知|栄|金山"),
    ("福岡", r"福岡|博多|北九州|天神"),
    ("東京", r"東京|新宿|渋谷|池袋|有明|銀座|日本橋|赤坂|六本木|天王洲|品川|お台場|横浜|神奈川|川崎|さいたま|埼玉|千葉|幕張|舞浜|八王子|町田|立川|北千住|中野|吉祥寺|三軒茶屋|下北沢|水道橋|浜松町|竹芝|豊洲|大手町|丸の内|有楽町|日比谷"),
]


def region_of(text: str) -> str | None:
    for region, pat in REGION_HINT:
        if re.search(pat, text):
            return region
    return None


class TheaterIndex:
    def __init__(self, theaters: list[dict]):
        self.items = []
        self.extra: dict[str, str] = {}      # 主催者の発表に出てきた、劇場リストに無い会場 → 地域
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

    def find_or_add(self, text: str, region_hint: str = "") -> str | None:
        """主催者の発表から：劇場リストに無い会場も、東名阪・福岡と分かれば新しい行として足す（見落とし防止）。"""
        hit = self.find(text)
        if hit:
            return hit
        name = re.sub(r"\s+", " ", nfkc(re.sub(r"[【\[][^】\]]*[】\]]|\(.*?\)|（.*?）", "", text))).strip(" ・/")
        if not (2 <= len(name) <= 30) or re.search(r"\d{4}|公演|ほか|他$|各地|全国|予定|未定|配信", name):
            return None
        if not re.search(r"劇場|ホール|シアター|座$|座\b|会館|センター|アリーナ|ドーム|HALL|Hall|THEATER|THEATRE|Theater|Theatre|ARENA", name):
            return None                      # 「東京・大阪」「福岡」のような地名だけのものは会場ではない
        region = {"東京": "東京", "神奈川": "東京", "埼玉": "東京", "千葉": "東京", "愛知": "名古屋", "名古屋": "名古屋",
                  "大阪": "大阪", "兵庫": "大阪", "京都": "大阪", "福岡": "福岡"}.get(region_hint.strip("【】[] ")) \
            or region_of(text)
        if not region:
            return None
        self.extra.setdefault(name, region)
        self.items.append((name, [squash(name)]))
        return name


# ---------------------------------------------------------------- 期間の文字列
RE_DAYRANGE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日[^～〜~]*?[～〜~]\s*(?:(\d{4})年)?(?:(\d{1,2})月)?(\d{1,2})日")
RE_DAYLIST = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日((?:[・、]\d{1,2}日)+)")
RE_ONEDAY = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
RE_UNTIL = re.compile(r"[～〜~]\s*(\d{4})年(\d{1,2})月(\d{1,2})日")
RE_MONTHRANGE = re.compile(r"(\d{4})年(\d{1,2})月\s*[～〜~]\s*(?:(\d{4})年)?(\d{1,2})月")
RE_MONTH = re.compile(r"(\d{4})年(\d{1,2})((?:[・、]\d{1,2})*)月")
RE_SEASON = re.compile(r"(\d{4})年\s*(春|夏|秋|冬)")


RE_SLASH = re.compile(r"(\d{4})[/.](\d{1,2})[/.](\d{1,2})(?:\s*\([^)]*\))?\s*(?:[～〜~\-]\s*(?:(?:(\d{4})[/.])?(\d{1,2})[/.])?(\d{1,2})(?!\d))?")


def parse_period(text: str, today: dt.date) -> tuple[dt.date, dt.date, str] | None:
    t = nfkc(text).replace("~", "～")
    t = re.sub(r"(?<=\d)\s+(?=[年月日/.])|(?<=[年月/.])\s+(?=\d)", "", t)      # 「2026年 12月19日」
    t = re.sub(r"(?<=[\d)])\s*[ーｰ―−]\s*(?=\d)", "～", t)                       # 「2027.4.29ｰ2027.5.5」
    t = re.sub(r"(\d{4})-(\d{2})-(\d{2})", r"\1/\2/\3", t)                      # ISO 形式
    t = re.sub(r"\s*\([月火水木金土日祝休・]{1,4}\)", "", t)                       # 曜日
    t = re.sub(r"(?<=月)\s*[-―–]\s*(?=\d)", "～", t)
    if m := RE_SLASH.search(t):
        y, mo, d, y2, mo2, d2 = m.groups()
        a = dt.date(int(y), int(mo), int(d))
        b = dt.date(int(y2 or y), int(mo2 or mo), int(d2)) if d2 else a
        if b < a and not y2:
            b = dt.date(b.year + 1, b.month, b.day)
        return a, b, "day"
    if m := RE_DAYRANGE.search(t):
        y, mo, d, y2, mo2, d2 = m.groups()
        a = dt.date(int(y), int(mo), int(d))
        b = dt.date(int(y2 or y), int(mo2 or mo), int(d2))
        if b < a and not y2:
            b = dt.date(b.year + 1, b.month, b.day)
        return a, b, "day"
    if m := RE_DAYLIST.search(t):
        y, mo, d, rest = m.groups()
        days = [int(d)] + [int(x) for x in re.findall(r"\d{1,2}", rest)]
        return dt.date(int(y), int(mo), min(days)), dt.date(int(y), int(mo), max(days)), "day"
    if "上演中" in t and (m := RE_UNTIL.search(t)):
        y, mo, d = map(int, m.groups())
        return month_start(today.year, today.month), dt.date(y, mo, d), "day"
    if m := RE_MONTHRANGE.search(t):
        y, mo, y2, mo2 = m.groups()
        a = month_start(int(y), int(mo))
        b = month_end(int(y2 or y), int(mo2))
        if b < a:
            b = month_end(int(y) + 1, int(mo2))
        return a, b, "month"
    if m := RE_ONEDAY.search(t):
        d = dt.date(*map(int, m.groups()))
        return d, d, "day"
    if m := RE_SEASON.search(t):
        y, s = int(m.group(1)), m.group(2)
        a, b = SEASON[s]
        return month_start(y, a), month_end(y, b), "season"
    if m := RE_MONTH.search(t):
        y, mo, rest = int(m.group(1)), int(m.group(2)), m.group(3)
        ms = [mo] + [int(x) for x in re.findall(r"\d{1,2}", rest)]
        return month_start(y, min(ms)), month_end(y, max(ms)), "month"
    return None


# ---------------------------------------------------------------- 東宝
def parse_toho(items: list[dict], index: TheaterIndex, today: dt.date) -> list[Run]:
    runs = []
    for it in items:
        title = nfkc(it.get("title", "")).strip()
        subs = [tw.strip_tags(x) for x in re.findall(r'works-link-001__subtext">([\s\S]*?)</p>', it.get("html", ""))]
        url = (re.search(r'href="(https?://[^"]+)"[^>]*works-link-001__btn', it.get("html", "")) or [None, ""])[1]
        if not subs:
            continue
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
            theater = index.find_or_add(venue_text)
            pr = parse_period(period, today) if theater else None
            if not pr:
                continue
            a, b, prec = pr
            note = next((s for s in subs if s.startswith("一般前売")), "")
            if prec != "day":
                note = (period + (" / " + note if note else "")).strip()
            runs.append(Run(theater, title, a, b, prec, {"東宝"}, "toho", url, note))
    return runs


# ---------------------------------------------------------------- 宝塚歌劇
RE_TZ_VENUE = re.compile(r"^(.+?)\s*\((東京都|兵庫県|大阪府|愛知県|神奈川県|福岡県|京都府|千葉県)\)$")


def parse_takarazuka(page: str, index: TheaterIndex, today: dt.date, base: str) -> list[Run]:
    runs = []
    for block in re.split(r"公演詳細を見る", page):
        lines = html_lines(block)
        titles = [l for l in lines if l.startswith("『")]
        if not titles:
            continue
        title = " / ".join(dict.fromkeys(titles))
        cast = []
        if "主な出演者" in lines:
            i = lines.index("主な出演者")
            if i + 1 < len(lines):
                cast = [re.sub(r"\s+", "", c) for c in re.split(r"[、,]", lines[i + 1]) if c.strip()]
        url = (re.search(r'href="(/revue/[^"]+)"', block) or [None, ""])[1]
        for i, l in enumerate(lines):
            m = RE_TZ_VENUE.match(l)
            if not m or i + 1 >= len(lines):
                continue
            theater = index.find(m.group(1))
            pr = parse_period(lines[i + 1], today) if theater else None
            if not pr:
                continue
            runs.append(Run(theater, title, pr[0], pr[1], pr[2], {"宝塚歌劇"}, "takara",
                            base + url if url else "", "", 0, MUSICAL, cast))
    return runs


# ---------------------------------------------------------------- 松竹
GENRE_SHOCHIKU = {"ミュージカル": MUSICAL, "歌舞伎": "歌舞伎", "演劇": "演劇・その他"}


def parse_shochiku(page: str, index: TheaterIndex, today: dt.date) -> list[Run]:
    runs = []
    for m in re.finditer(r'<div class="info">([\s\S]*?)<span class="time">([^<]*)</span>', page):
        body, period = m.groups()
        genre = (re.search(r'<p class="general_theater">([^<]*)</p>', body) or [None, ""])[1].strip()
        a = re.search(r'<a class="description" href="([^"]+)">([\s\S]*?)</a>', body)
        venue = (re.search(r'class="venue">[\s\S]*?<span>([^<]*)</span>', body) or [None, ""])[1]
        theater = index.find(venue)
        pr = parse_period(period, today) if theater and a else None
        if not pr:
            continue
        title = " ".join(html_lines(a.group(2)))
        runs.append(Run(theater, title, pr[0], pr[1], pr[2], {"松竹"}, "other", a.group(1), "", 0,
                        GENRE_SHOCHIKU.get(genre, "演劇・その他")))
    return runs


# ---------------------------------------------------------------- 劇場公式サイト
def split_cast(text: str) -> list[str]:
    """出演者欄を名前に分ける。区切りは ／ 、 , 全角空白 と2つ以上の空白。
    それらの区切りが無い行は半角空白でも区切り、1文字だけの断片は前の名前に戻す（「佐藤 大」）。
    中黒は外国名に使うので区切らない。"""
    t = re.sub(r"^.*?(出\s*演|主な出演者)\s*[］\]:：]*\s*", "", text)
    t = re.sub(r"[<＜][^>＞]*[>＞]", "／", t)
    t = re.sub(r"（[^）]*）|\([^)]*\)", "", t)
    t = re.sub(r"\s*(ほか|他)\s*$|\s*(ほか|他)[\s／/、,].*$", "", t)
    if re.search(r"[／/、,，　]|\s{2,}", t):
        parts = re.split(r"[／/、,，　]|\s{2,}", t)
        names = [re.sub(r"\s+", "", nfkc(x)) for x in parts]
    else:
        names = []
        for x in nfkc(t).split():
            if len(x) == 1 and names:
                names[-1] += x
            else:
                names.append(x)
    return [n for n in names if 2 <= len(n) <= 15]


def parse_yaesu(data, theater: str) -> list[Run]:
    """東京建物 ぴあ シアター（公式CMSのJSON）。カテゴリ「シアター」のみ。"""
    items = data.values() if isinstance(data, dict) else data
    runs = []
    for it in items:
        f = it.get("document", {}).get("fields", {}).get("default", {}).get("mapValue", {}).get("fields", {})
        title = f.get("title", {}).get("stringValue", "")
        cat = json.dumps(f, ensure_ascii=False)
        if not title or '"シアター"' not in cat:
            continue
        period = next((v.get("stringValue", "") for v in f.values()
                       if isinstance(v, dict) and RE_SLASH.search(v.get("stringValue", "") or "")), "")
        url = next((v.get("stringValue") for k, v in f.items() if isinstance(v, dict) and k != "cover"
                    and str(v.get("stringValue", "")).startswith("http")
                    and "storage.googleapis" not in v.get("stringValue", "")), "")
        pr = parse_period(period, dt.date.today())
        if pr:
            runs.append(Run(theater, nfkc(title), pr[0], pr[1], "day", {"劇場公式"}, "other", url or
                            "https://www.yaesu.theater-conference.jp/event/all"))
    return runs


def parse_misonoza(page: str, theater: str, today: dt.date) -> list[Run]:
    runs = []
    for m in re.finditer(r'class="set-lineup-textbox">([\s\S]*?)</div>\s*</div>', page):
        box = m.group(1)
        day = re.search(r'set-lineup-day">([\s\S]*?)</p>', box)
        tit = re.search(r'set-lineup-tit">([\s\S]*?)</h1>', box)
        if not (day and tit):
            continue
        pr = parse_period(tw.strip_tags(day.group(1)), today)
        if not pr:
            continue
        href = (re.search(r'href="([^"]+\.html)"', tit.group(1)) or [None, ""])[1]
        url = ("https://www.misonoza.co.jp/lineup/" + href) if href and not href.startswith("http") else (href or
              "https://www.misonoza.co.jp/lineup/")
        text = (re.search(r'set-lineup-text">([\s\S]*)', box) or [None, ""])[1]
        raw_lines = [htmlmod.unescape(re.sub(r"<[^>]+>", "", x)).strip()
                     for x in re.split(r"<br\s*/?>|</p>", text, flags=re.I)]   # 全角空白を残すため html_lines は使わない
        cast_line = next((l for l in raw_lines if re.search(r"出\s*演|主な出演者", l)), "")
        runs.append(Run(theater, " ".join(html_lines(tit.group(1))), pr[0], pr[1], pr[2], {"劇場公式"}, "other",
                        url, "", 0, "", split_cast(cast_line) if cast_line else []))
    return runs


# 劇場公式の一覧ページ（汎用）：期間の行と、その行か直前の行にある作品名を組にする
RE_NOT_PERIOD = re.compile(r"発売|受付|販売|先行|締切|抽選|更新|掲載|公開|開場時間|配信|募集|お知らせ|NEWS|News")
RE_NOT_TITLE = re.compile(r"^(期間|日程|会期|会場|公演期間|公演日程|上演期間|日時|詳細|チケット|一般発売|料金|お問い?合わ?せ|"
                          r"ARCHIVE|終了公演|もっと見る|詳しく見る|MORE|More|more|NEW|New|開場|開演|主催|出演|LINEUP|"
                          r"公演ラインナップ|ラインナップ|SCHEDULE|Schedule|EVENT|Event|一覧|TOP|HOME|ホール|シアター|劇場)$")
RE_NEWSY = re.compile(r"決定|お知らせ|発表|について|変更|中止|延期|公開|更新|募集|ご案内|ご来場|注意")
RE_DATEBITS = re.compile(r"\d{4}\s*年|\d{4}\s*[年/.]\s*\d{1,2}\s*[月/.]?\s*(\d{1,2}\s*日?)?|\(.\)|（.）|[～〜~\-–]|\d{1,2}\s*[月日]|"
                         r"(公演)?期間|日程|会期|[:：]|春|夏|秋|冬|頃|予定|上演|\d{1,2}:\d{2}")


def strip_dates(line: str) -> str:
    t = RE_DATEBITS.sub(" ", line)
    return re.sub(r"\s+", " ", t).strip(" /・|｜")


def parse_official_generic(page: str, theater: str, today: dt.date, url: str = "") -> list[Run]:
    lines = html_lines(page)
    out, seen = [], set()
    for i, l in enumerate(lines):
        if len(l) > 90 or RE_NOT_PERIOD.search(l):
            continue
        pr = parse_period(l, today)
        if not pr or pr[1] < today - dt.timedelta(days=31) or pr[0] > today + dt.timedelta(days=1100):
            continue
        rest = strip_dates(l)
        title = rest if (len(rest) >= 3 and not RE_NOT_TITLE.match(rest) and not re.fullmatch(r"[\d\s]+", rest)) else None
        if not title:
            for j in range(i - 1, max(-1, i - 5), -1):
                c = lines[j]
                if parse_period(c, today) or RE_NOT_TITLE.match(c) or not (2 <= len(c) <= 70):
                    continue
                title = c
                break
        if not title or RE_NEWSY.search(title):
            continue
        k = (squash(title), pr[0])
        if k in seen:
            continue
        seen.add(k)
        out.append(Run(theater, title, pr[0], pr[1], pr[2], {"劇場公式"}, "other", url))
    return out


def fetch_official(f: bot.Fetcher, t: dict, today: dt.date, index: "TheaterIndex | None" = None) -> list[Run] | None:
    """劇場設定の official に応じて公式サイトから取得。対象外は None。"""
    kind = t.get("official")
    if kind == "yaesu":
        import base64
        q = {"uid": "x", "project_id": "2SsM06kVN7AbkKCqMMbS", "schema_key": "Dzl72c1w",
             "filters": "NKqpPSxb:boolean[equals]false", "orders": "Q1jBflEv", "offset": 0, "limit": 50}
        body = f.get("https://api.cms.studiodesignapp.com/v2/search?q="
                     + base64.b64encode(json.dumps(q, separators=(",", ":")).encode()).decode())
        return parse_yaesu(json.loads(body), t["name"]) if body else []
    if kind == "misonoza":
        body = f.get("https://www.misonoza.co.jp/lineup/")
        return parse_misonoza(body.decode("utf-8", "replace"), t["name"], today) if body else []
    if kind == "orb":
        body = f.get("https://theatre-orb.com/data/calendar/japanese/orb.json")
        return parse_orb(json.loads(body), t["name"]) if body else []
    if kind == "tdp":
        body = f.get("https://tdp.tv-asahi.co.jp/theater/event/json/lineup.json")
        return parse_tdp(json.loads(body), t["name"]) if body else []
    if kind == "blocks":
        spec = t["official_spec"]
        body = f.get(spec["url"])
        return parse_official_blocks(body.decode("utf-8", "replace"), spec, t["name"], today, index) if body else []
    if kind == "forum":
        return fetch_forum(f, t["name"], today, t.get("forum_hall", "ホールC"))
    if kind == "generic":
        u = t["official_url"]
        body = f.get(u)
        return parse_official_generic(body.decode("utf-8", "replace"), t["name"], today, u) if body else []
    return None


def parse_forum_month(page: str) -> list[tuple[str, str]]:
    """東京国際フォーラムのイベントカレンダー（月）から (id, 催事名)。"""
    out = []
    for m in re.finditer(r'href="detail\.html\?id=([\w]+)"[^>]*>([\s\S]*?)</a>', page):
        title = re.sub(r"\s+", " ", tw.strip_tags(m.group(2))).strip()
        if title and (m.group(1), title) not in out:
            out.append((m.group(1), title))
    return out


def parse_forum_detail(page: str) -> dict:
    lines = html_lines(page)
    def after(label):
        for i, l in enumerate(lines):
            if l == label and i + 1 < len(lines):
                return lines[i + 1]
        return ""
    hall = after("会場")
    dates = []
    i = next((i for i, l in enumerate(lines) if l == "開催日時"), None)
    if i is not None:
        for l in lines[i + 1:i + 6]:
            if l in ("料金", "会場", "お問合わせ"):
                break
            dates += re.findall(r"(\d{4})年(\d{1,2})月(\d{1,2})日", l)
    ds = sorted({dt.date(int(y), int(mo), int(d)).isoformat() for y, mo, d in dates})
    return {"hall": hall, "dates": ds}


def fetch_forum(f: bot.Fetcher, theater: str, today: dt.date, hall: str, months: int = 13, max_detail: int = 150) -> list[Run]:
    cache_p = ROOT / "state" / "forum_events.json"
    cache = json.loads(cache_p.read_text("utf-8")) if cache_p.exists() else {}
    base = "https://www.t-i-forum.co.jp/visitors/event/"
    seen: dict[str, str] = {}
    for k in range(months):
        y, mo = today.year + (today.month - 1 + k) // 12, (today.month - 1 + k) % 12 + 1
        body = f.get(f"{base}?year={y}&month={mo}")
        if not body:
            continue
        got = parse_forum_month(body.decode("utf-8", "replace"))
        if not got and k > 2:
            break                              # 先の月は未掲載
        for i, title in got:
            seen.setdefault(i, title)
    fetched = 0
    for i, title in seen.items():
        c = cache.get(i)
        if (not c or (today - dt.date.fromisoformat(c["date"])).days > 30) and fetched < max_detail:
            body = f.get(f"{base}detail.html?id={i}")
            fetched += 1
            if body:
                c = {"date": today.isoformat(), "title": title, **parse_forum_detail(body.decode("utf-8", "replace"))}
                cache[i] = c
    cache_p.parent.mkdir(exist_ok=True)
    cache_p.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
    by_title: dict[str, list[str]] = {}
    for i in seen:
        c = cache.get(i)
        if c and hall in c.get("hall", "") and c.get("dates"):
            by_title.setdefault(c["title"], []).extend(c["dates"])
    out = []
    for title, ds in by_title.items():
        ds = sorted(ds)
        out.append(Run(theater, nfkc(title), dt.date.fromisoformat(ds[0]), dt.date.fromisoformat(ds[-1]), "day",
                       {"劇場公式"}, "other", base))
    return out


def parse_horipro(page: str, index: TheaterIndex, today: dt.date) -> list[Run]:
    """ホリプロステージのトップの上演ラインアップ。地域ごとに期間と会場が <br> で並ぶ。"""
    runs = []
    for b in re.split(r'<li class="lineup__unit">', page)[1:]:
        tm = re.search(r'lineup__title">([\s\S]*?)</h3>', b)
        pm = re.search(r'lineup__period">([\s\S]*?)</p>', b)
        vm = re.search(r'lineup__place">([\s\S]*?)</p>', b)
        lm = re.search(r'lineup__link" href="([^"]+)"', b)
        if not (tm and pm and vm):
            continue
        title = re.sub(r"^(?:[A-Za-z0-9 .&'’]+ presents|[^ ]+ presents)\s*", "", nfkc(tw.strip_tags(tm.group(1))).strip())
        periods = [tw.strip_tags(x).strip() for x in re.split(r"<br\s*/?>", pm.group(1)) if tw.strip_tags(x).strip()]
        places = [tw.strip_tags(x).strip() for x in re.split(r"<br\s*/?>", vm.group(1)) if tw.strip_tags(x).strip()]
        label = lambda x: (re.match(r"^【([^】]+)】", x) or [None, ""])[1]
        pairs = []
        if len(periods) == len(places):
            pairs = list(zip(places, periods))
        else:
            by = {label(p): p for p in periods}
            pairs = [(pl, by.get(label(pl), periods[0])) for pl in places]
        for place, period in pairs:
            th = index.find_or_add(re.sub(r"^【[^】]+】", "", place), label(place))
            pr = parse_period(re.sub(r"^【[^】]+】", "", period), today)
            if th and pr and pr[1] >= today - dt.timedelta(days=31):
                runs.append(Run(th, title, pr[0], pr[1], pr[2], {"ホリプロ"}, "other", lm.group(1) if lm else
                                "https://horipro-stage.jp/"))
    return runs


def parse_official_blocks(page: str, spec: dict, theater: str, today: dt.date,
                          index: "TheaterIndex | None" = None) -> list[Run]:
    """劇場公式の一覧ページ（設定の正規表現で 1作品ずつのかたまりを切り出す）。
    spec のキー: block（かたまりの開始）, title, date（複数一致は date_join で連結）, link,
    venue と venue_map（複数劇場の施設）, pairs（会場と期間の組が複数あるとき。venue_map の "*" は劇場リストで照合）,
    title_strip（作品名から除く文字列の正規表現）"""
    def venue_of(v: str) -> str | None:
        v = tw.strip_tags(v)
        hit = next((name for key, name in spec.get("venue_map", {}).items() if key != "*" and key in v), None)
        if not hit and spec.get("venue_map", {}).get("*") and index:
            hit = index.find_or_add(v)
        return hit

    parts = re.split(spec["block"], page)[1:]
    out, seen = [], set()
    for b in parts:
        tm = re.search(spec["title"], b)
        if not tm:
            continue
        title = re.sub(r"\s+", " ", tw.strip_tags(re.sub(r"<br\s*/?>", " ", tm.group(1)))).strip()
        if spec.get("title_strip"):
            title = re.sub(spec["title_strip"], "", title).strip()
        if not title or RE_NEWSY.search(title):
            continue
        if spec.get("pairs"):
            pairs = [(venue_of(v), d) for v, d in re.findall(spec["pairs"], b)]
        else:
            dates = re.findall(spec["date"], b)
            if not dates:
                continue
            th = theater
            if spec.get("venue"):
                vm = re.search(spec["venue"], b)
                th = venue_of(vm.group(1)) if vm else None
            pairs = [(th, spec.get("date_join", " ").join(tw.strip_tags(d) for d in dates))]
        lm = re.search(spec["link"], b) if spec.get("link") else None
        url = urllib.parse.urljoin(spec["url"], htmlmod.unescape(lm.group(1))) if lm else spec["url"]
        for th, dtext in pairs:
            if not th:
                continue
            pr = parse_period(tw.strip_tags(dtext), today)
            if not pr or pr[1] < today - dt.timedelta(days=31):
                continue
            if (th, title, pr[0]) in seen:      # スライダーの複製など
                continue
            seen.add((th, title, pr[0]))
            out.append(Run(th, nfkc(title), pr[0], pr[1], pr[2], {"劇場公式"}, "other", url))
    return out


def parse_orb(data: dict, theater: str) -> list[Run]:
    out = []
    for k, v in data.items():
        if v.get("blank") or not v.get("start") or not v.get("end"):
            continue
        a, b = dt.date.fromisoformat(v["start"]), dt.date.fromisoformat(v["end"])
        days = [x for x in (v.get("date_all") or "").split(",") if x.strip()]
        prec = "month" if len(days) <= 1 and a.day == 1 else "day"
        title = " ".join(x for x in (v.get("subtitle", "") if "ミュージカル" in v.get("subtitle", "") else "",
                                     v["title"]) if x)
        out.append(Run(theater, nfkc(title), a, b, prec, {"劇場公式"}, "other",
                       urllib.parse.urljoin("https://theatre-orb.com/", v.get("url") or "/lineup/")))
    return out


def parse_tdp(items: list, theater: str) -> list[Run]:
    out = []
    for v in items:
        if v.get("category") not in (None, "theater") or not v.get("startDate"):
            continue
        a = dt.date.fromisoformat(v["startDate"])
        b = dt.date.fromisoformat(v.get("endDate") or v["startDate"])
        prec = "day"
        if v.get("dateUnfixed") and (pr := parse_period(v["dateUnfixed"], a)):
            a, b, prec = pr
        out.append(Run(theater, nfkc(v["title"]), a, b, prec, {"劇場公式"}, "other",
                       v.get("link") or "https://tdp.tv-asahi.co.jp/theater/event/"))
    return out


# ---------------------------------------------------------------- e+
def eplus_runs(perfs: list[tw.Perf], theater: str) -> list[Run]:
    groups: dict[str, list[tw.Perf]] = {}
    for p in perfs:
        groups.setdefault(tw.show_key(p.title) or squash(p.title), []).append(p)
    runs = []
    for k, ps in groups.items():
        ps.sort(key=lambda x: x.date)
        producer = "takara" if "宝塚" in ps[0].title else "other"
        runs.append(Run(theater, tw.display_title(ps[0].title), ps[0].date, ps[-1].date, "day", {"e+"}, producer,
                        ps[0].url, "", len(ps), MUSICAL if producer == "takara" else ""))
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
        page = body.decode("utf-8", "replace")
        got = tw.parse_eplus_list(page, require_venue=False, keep_lottery=True)
        buyable = {x.url for x in tw.parse_eplus_list(page, require_venue=False, keep_lottery=False)}
        for x in got:
            x.lottery = x.url not in buyable
        out += got
        if len(got) < 50:
            break
    return out


def collect_musical_keys(f: bot.Fetcher, pages: int) -> set[str]:
    keys = set()
    for p in range(1, pages + 1):
        body = f.get("https://eplus.jp/sf/play/musical" + ("" if p == 1 else f"/p{p}"))
        if not body:
            continue
        got = tw.parse_eplus_list(body.decode("utf-8", "replace"), require_venue=False, keep_lottery=True)
        if not got:
            break
        keys |= {tw.show_key(x.title) for x in got if tw.show_key(x.title)}
    return keys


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
                            dt.datetime.strptime(s["to"], "%Y%m%d").date(), "day", {"劇団四季"}, "shiki", url,
                            "", 0, MUSICAL))
    return list({(r.theater, r.title, r.start): r for r in runs}.values())


# ---------------------------------------------------------------- 統合
def merge(runs: list[Run]) -> list[Run]:
    """同じ劇場・同じ作品（名前の前方一致、または期間がほぼ一致）を1本に。日程確定があれば月・季節は捨てる。"""
    by_theater: dict[str, list[Run]] = {}
    for r in runs:
        by_theater.setdefault(r.theater, []).append(r)
    out = []
    for theater, rs in by_theater.items():
        groups: list[list[Run]] = []
        for r in sorted(rs, key=lambda x: (len(tw.show_key(x.title)), x.start)):
            k = tw.show_key(r.title)
            for g in groups:
                g0 = g[0]
                gk = tw.show_key(g0.title)
                near = abs((r.start - g0.start).days) < 200
                same_name = k and gk and (k.startswith(gk) or gk.startswith(k)) and len(min(k, gk, key=len)) >= 3
                inter = (min(r.end, g0.end) - max(r.start, g0.start)).days + 1
                union = (max(r.end, g0.end) - min(r.start, g0.start)).days + 1
                same_dates = r.precision == g0.precision == "day" and inter > 0 and inter / union >= 0.8 and union >= 4
                if (same_name and near) or same_dates:
                    g.append(r)
                    break
            else:
                groups.append([r])
        for g in groups:
            base = [x for x in g if x.precision == "day"] or g
            pick = min(base, key=lambda x: (x.producer == "other", "e+" in x.source))
            genres = [x.genre for x in g if x.genre]
            out.append(Run(theater, pick.title, min(x.start for x in base), max(x.end for x in base), pick.precision,
                           set().union(*[x.source for x in g]),
                           next((x.producer for x in g if x.producer != "other"), "other"),
                           next((x.url for x in g if x.url and "e+" not in x.source),
                                next((x.url for x in g if x.url), "")),
                           next((x.note for x in g if x.note), ""), sum(x.perfs for x in g),
                           MUSICAL if MUSICAL in genres else (genres[0] if genres else ""),
                           list(dict.fromkeys(c for x in g for c in x.cast))))
    return out


# ---------------------------------------------------------------- e+ 作品ページ（ジャンル・出演者）
RE_EPLUS_ID = re.compile(r"eplus\.jp/sf/detail/(\d{10})")


RE_STAFF = re.compile(r"演出|音楽|振付|台本|脚本|翻訳|訳詞|美術|照明|衣裳|衣装|原作|作曲|作詞|編曲|監修|企画|制作|製作|主催|指揮|"
                      r"プロデュー|ステージング|歌唱指導|ヘアメイク|映像|音響|舞台監督|^作$|^作[・･]|上演台本|CREATIVE|STAFF|スタッフ")


def parse_eplus_detail(page: str) -> dict:
    crumbs = re.findall(r'breadcrumb-list__trigger" href="([^"]+)"[^>]*><span[^>]*>([^<]*)</span>', page)
    path = "/".join(htmlmod.unescape(n) for h, n in crumbs[1:-1])          # TOP と作品名を除く
    hrefs = [h for h, n in crumbs[1:-1]]
    cast, staff = [], []
    m = re.search(r"<dt>\s*出演\s*</dt>\s*<dd>([\s\S]*?)</dd>", page)
    if m:
        in_staff = False
        for line in re.split(r"<br\s*/?>", m.group(1)):
            line = nfkc(htmlmod.unescape(re.sub(r"<[^>]+>", "", line))).strip()
            if not line:
                continue
            if re.match(r"^(CREATIVES?|STAFF|スタッフ)\b", line, re.I):
                in_staff = True
                continue
            # 「作・演出:A 出演:B C」のように1行に混在 → 出演以降だけを出演者に
            if "出演" in line and not line.startswith("出演"):
                head, _, line = line.partition("出演")
                staff += split_cast("出演:" + re.sub(r"^.*?[:：]", "", head))
                line = "出演" + line
            pm = re.match(r"^([^:：]{1,20})[:：]\s*(.*)$", line)
            label = pm.group(1) if pm else ""
            if in_staff or (label and RE_STAFF.search(label) and "出演" not in label) or \
                    (not pm and re.match(r"^(作|演出|脚本|原作|音楽|振付|翻訳|訳詞|作詞|作曲|編曲|上演台本)[\s・･]", line)):
                staff += split_cast("出演:" + (pm.group(2) if pm else re.sub(r"^\S+\s+", "", line)))
                continue
            body = pm.group(2) if (pm and "出演" not in label) else (pm.group(2) if pm else line)
            for n in split_cast("出演:" + body):
                n = re.sub(r"\(.*?\)$", "", n)
                if n not in cast:
                    cast.append(n)
    cast = [n for n in cast if n not in staff]
    return {"v": 2, "genre_path": path, "hrefs": hrefs, "cast": cast, "staff": staff}


def genre_from_eplus(d: dict) -> str:
    h = " ".join(d.get("hrefs", []))
    p = d.get("genre_path", "")
    if "ミュージカル" in p or "/musical" in h:
        return MUSICAL
    if "/sf/music" in h or "/sf/classic" in h:
        return "コンサート"
    hrefs = d.get("hrefs") or []
    if hrefs and not hrefs[0].startswith("/sf/play"):
        return "コンサート"              # 演劇・舞台の分類に入っていないもの（ライブ・トーク等）
    if "/sf/sports" in h or "/sf/event" in h:
        return "スポーツ・イベント"
    if "お笑い" in p and "演劇" not in p.split("/")[-1]:
        return ""
    if "歌舞伎" in p or "伝統芸能" in p:
        return "歌舞伎"
    return ""


def enrich_from_eplus(f: bot.Fetcher, runs: list[Run], today: dt.date, max_fetch: int) -> int:
    cache_p = ROOT / "state" / "eplus_detail.json"
    cache = json.loads(cache_p.read_text("utf-8")) if cache_p.exists() else {}
    fetched = 0
    for r in runs:
        m = RE_EPLUS_ID.search(r.url or "")
        if not m or r.genre not in ("", "演劇・その他", MUSICAL):
            continue                          # 歌舞伎・コンサート等は詳細を取らない
        k = m.group(1)
        c = cache.get(k)
        if (not c or c.get("v") != 2 or (today - dt.date.fromisoformat(c["date"])).days > 7) and fetched < max_fetch:
            body = f.get(f"https://eplus.jp/sf/detail/{k}")
            fetched += 1
            if body:
                c = {"date": today.isoformat(), **parse_eplus_detail(body.decode("utf-8", "replace"))}
                cache[k] = c
        if not c:
            continue
        g = genre_from_eplus(c)
        if g and (not r.genre or r.genre == "演劇・その他"):
            r.genre = g
        if r.genre != MUSICAL:
            continue                          # ミュージカル以外は出演者を持たない
        for n in c.get("cast", []):
            if n not in r.cast:
                r.cast.append(n)
    cache_p.parent.mkdir(exist_ok=True)
    cache_p.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
    return fetched


# ---------------------------------------------------------------- 作品公式サイトの出演者欄
RE_CAST_START = re.compile(r'id="cast"|id="CAST"|<h\d[^>]*>(?:\s|<[^>]+>)*(?:CAST|Cast|キャスト|出演者?)(?:\s|<[^>]+>)*', re.I)
RE_CAST_END = re.compile(r'id="(?:staff|creative|creatives|ticket|schedule|story|access|news)"|<h\d[^>]*>(?:\s|<[^>]+>)*'
                         r'(?:STAFF|Staff|スタッフ|CREATIVES?|クリエイティブ|TICKET|チケット|SCHEDULE|スケジュール|STORY)', re.I)
RE_NAME_CLASS = re.compile(r'class="[^"]*\b(?:name|cast-name|castname|cast_name)\b[^"]*"[^>]*>\s*([^<]{2,24}?)\s*<')
RE_JNAME = re.compile(r"^[一-龥々〆ヵヶぁ-んァ-ヴー・=A-Za-z]{2,12}$")


def parse_official_cast(page: str) -> tuple[list[str], str | None]:
    """作品公式ページの出演者欄から名前を取る。見つからず別ページの出演者一覧へのリンクがあれば、その URL を返す。"""
    m = RE_CAST_START.search(page)
    if not m:
        link = re.search(r'href="([^"#]*cast[^"#]*\.html?|[^"#]*/cast/?)"', page, re.I)
        return [], (link.group(1) if link else None)
    sec = page[m.start():m.start() + 60000]
    e = RE_CAST_END.search(sec, m.end() - m.start())
    if e:
        sec = sec[:e.start()]
    names = [htmlmod.unescape(x).strip() for x in RE_NAME_CLASS.findall(sec)]
    if len(names) < 2:                       # 名前のクラスが無いページ：行ごとに「出演：A／B」か、名前だけの行
        lines = html_lines(sec)
        names = []
        for l in lines:
            if re.search(r"出\s*演|キャスト", l) and re.search(r"[／/、]", l):
                names += split_cast(l)
        if not names:
            names = [re.sub(r"\s+", "", l) for l in lines if RE_JNAME.match(re.sub(r"\s+", "", l))
                     and not re.search(r"役|CAST|キャスト|出演|Wキャスト|トリプル|ほか|COMMENT|PROFILE", l)]
    out = []
    for n in names:
        n = re.sub(r"\s+", "", nfkc(n))
        n = re.sub(r"[(（].*?[)）]", "", n)
        if 2 <= len(n) <= 15 and n not in out:
            out.append(n)
    return out, None


def enrich_from_official(f: bot.Fetcher, runs: list[Run], today: dt.date, max_fetch: int) -> int:
    cache_p = ROOT / "state" / "official_cast.json"
    cache = json.loads(cache_p.read_text("utf-8")) if cache_p.exists() else {}
    fetched = 0
    for r in runs:
        u = r.url or ""
        if not u.startswith("http") or "eplus.jp" in u or r.producer in ("shiki", "takara") or r.cast or r.genre != MUSICAL:
            continue
        if re.search(r"(misonoza|nissaytheatre|toshima-theatre|gingeki|kinokuniya|hakuhinkan|yaesu|tokyu-kabukicho|"
                     r"shochiku\.co\.jp/play/schedules/?$|theater-h\.jp/schedule)", u) and not re.search(r"/(lineup|event|archives)/.+", u):
            continue                          # 劇場の一覧ページそのもの
        c = cache.get(u)
        if (not c or (today - dt.date.fromisoformat(c["date"])).days > 7) and fetched < max_fetch:
            body = f.get(u)
            fetched += 1
            cast, sub = parse_official_cast(body.decode("utf-8", "replace")) if body else ([], None)
            if not cast and sub and fetched < max_fetch:
                body2 = f.get(urllib.parse.urljoin(u, sub))
                fetched += 1
                if body2:
                    cast, _ = parse_official_cast(body2.decode("utf-8", "replace"))
            c = {"date": today.isoformat(), "cast": cast}
            cache[u] = c
        for n in (c or {}).get("cast", []):
            if n not in r.cast:
                r.cast.append(n)
    cache_p.parent.mkdir(exist_ok=True)
    cache_p.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
    return fetched


def classify_all(runs: list[Run], musical_keys: set[str], watch: list[str]) -> list[Run]:
    wk = [tw.show_key(w) for w in watch]
    for r in runs:
        if not r.genre:
            r.genre = classify(r.title, musical_keys, wk)
    return runs


# ---------------------------------------------------------------- 出力
def build(cfg: dict, runs: list[Run], today: dt.date, generated: dt.datetime, failed=(),
          extra: dict[str, str] | None = None) -> dict:
    sc = cfg["schedule"]
    theaters = list(sc["theaters"])
    names = {t["name"] for t in theaters}
    used = {r.theater for r in runs}
    for name, region in (extra or {}).items():       # 主催者の発表で見つかった会場（作品があるものだけ）
        if name not in names and name in used:
            theaters.append({"region": region, "name": name, "size": "M", "extra": True})
    order = {r: i for i, r in enumerate(dict.fromkeys(t["region"] for t in sc["theaters"]))}
    theaters.sort(key=lambda t: (order.get(t["region"], 99), bool(t.get("extra"))))
    # ツアー先（福岡など）は、東名阪でも上演する作品だけ残す
    tour = {t["name"] for t in theaters if t.get("tour_only")}
    if tour:
        home_keys = [tw.show_key(r.title) for r in runs if r.theater not in tour and r.precision != "closed"]
        def on_tour(r):
            k = tw.show_key(r.title)
            return any(k and h and (k.startswith(h[:5]) or h.startswith(k[:5])) for h in home_keys)
        runs = [r for r in runs if r.theater not in tour or on_tour(r)]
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
        "theaters": [{"region": t["region"], "name": t["name"], "size": t.get("size", "M"),
                      "failed": t["name"] in failed, "extra": bool(t.get("extra")), "tour": bool(t.get("tour_only"))}
                     for t in theaters],
        "runs": [{"t": r.theater, "title": r.title, "from": r.start.isoformat(), "to": r.end.isoformat(),
                  "p": r.precision, "co": r.producer, "src": sorted(r.source), "url": r.url, "note": r.note,
                  "genre": r.genre or "演劇・その他", "cast": r.cast, "beyond": r.end >= end}
                 for r in sorted(keep, key=lambda x: (x.theater, x.start))],
    }


def render(data: dict) -> str:
    tpl = (ROOT / "templates" / "schedule.html").read_text("utf-8")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return tpl.replace("/*__DATA__*/null", payload)


def run(cfg: dict) -> dict:
    now = dt.datetime.now(JST)
    today = now.date()
    sc = cfg["schedule"]
    index = TheaterIndex(sc["theaters"])
    f = bot.Fetcher(cfg["fetch"]["delay_sec"])
    runs: list[Run] = []
    failed: list[str] = []

    def source(name, fn):
        try:
            got = fn()
            log(f"{name}: {len(got)}件")
            return got
        except Exception as e:
            log(f"{name}: 取得失敗 {e!r}")
            return []

    def toho():
        body = f.get("https://www.toho.co.jp/stage/lineup/json/lineup.json")
        return parse_toho(json.loads(body), index, today) if body else []

    def shiki():
        body = f.get("https://www.shiki.jp/api_stage_list", headers=tw.SHIKI_XHR)
        return shiki_runs(json.loads(body), index) if body else []

    def takara():
        out = []
        for path in ("/revue/index.html", "/revue/other.html"):
            body = f.get("https://kageki.hankyu.co.jp" + path)
            if body:
                out += parse_takarazuka(body.decode("utf-8", "replace"), index, today, "https://kageki.hankyu.co.jp")
        return out

    def shochiku():
        out = []
        for p in range(1, 6):
            body = f.get("https://www.shochiku.co.jp/play/schedules/" + ("" if p == 1 else f"?pageno={p}"))
            if not body:
                break
            page = body.decode("utf-8", "replace")
            out += parse_shochiku(page, index, today)
            if f"pageno={p + 1}" not in page:
                break
        return out

    def officials():
        out = []
        for t in sc["theaters"]:
            try:
                got = fetch_official(f, t, today, index)
                if got is None:
                    continue
                log(f"  公式 {t['name']}: {len(got)}件")
                out += got
            except Exception as e:
                log(f"  公式 {t['name']}: 取得失敗 {e!r}")
        return out

    runs += source("劇場公式", officials)
    runs += source("東宝", toho)

    def horipro():
        body = f.get("https://horipro-stage.jp/")
        return parse_horipro(body.decode("utf-8", "replace"), index, today) if body else []

    runs += source("ホリプロ", horipro)
    runs += source("劇団四季", shiki)
    runs += source("宝塚歌劇", takara)
    runs += source("松竹", shochiku)
    musical_keys = collect_musical_keys(f, sc.get("musical_list_pages", 12))
    log(f"e+ ミュージカル判定用: {len(musical_keys)}作品")

    cache_path = ROOT / "state" / "eplus_venues.json"
    cache = json.loads(cache_path.read_text("utf-8")) if cache_path.exists() else {}
    targets = [t for t in sc["theaters"] if t.get("eplus")]
    pending: list[dict] = []
    for attempt in (1, 2):           # 失敗した劇場は最後にもう一度
        if attempt == 2:
            if not pending:
                break
            log(f"e+ 取得失敗 {len(pending)}館を60秒後に再取得します")
            time.sleep(60)
            targets, pending = pending, []
        for t in targets:
            perfs = collect_eplus_venue(f, t["eplus"], sc.get("eplus_max_pages", 4))
            if perfs is None:
                pending.append(t)
                continue
            cache[str(t["eplus"])] = {"date": today.isoformat(), "perfs": [
                {"title": p.title, "d": p.date.isoformat(), "time": p.time, "st": p.status, "url": p.url,
                 "lot": getattr(p, "lottery", False)}
                for p in perfs]}
            got = eplus_runs(perfs, t["name"])
            log(f"  e+ {t['name']}: {len(perfs)}公演回 → {len(got)}本")
            runs += got
    for t in pending:
        c = cache.get(str(t["eplus"]))
        if c and (today - dt.date.fromisoformat(c["date"])).days <= 7:
            perfs = [tw.Perf(x["title"], dt.date.fromisoformat(x["d"]), x["time"], "", x["st"], "e+", x["url"])
                     for x in c["perfs"]]
            runs += eplus_runs(perfs, t["name"])
            log(f"  e+ {t['name']}: 取得失敗のため {c['date']} 時点のデータを使用")
        else:
            failed.append(t["name"])
            log(f"  e+ {t['name']}: 取得失敗（前回データなし）")
    cache_path.parent.mkdir(exist_ok=True)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")

    runs = classify_all(runs, musical_keys, cfg["filter"]["watchlist"])
    n = enrich_from_eplus(f, runs, today, sc.get("eplus_detail_max_fetch", 150))
    log(f"e+ 作品ページ（ジャンル・出演者）: 新規取得 {n}件")
    n = enrich_from_official(f, runs, today, sc.get("official_cast_max_fetch", 120))
    log(f"作品公式サイト（出演者）: 新規取得 {n}件")
    for r in runs:
        if r.genre != MUSICAL:
            r.cast = []                       # ミュージカル以外は出演者を出さない
    if index.extra:
        log(f"主催者の発表で見つかった劇場リスト外の会場: {len(index.extra)}館 " + "、".join(index.extra))
    data = build(cfg, merge(runs), today, now, failed, index.extra)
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
