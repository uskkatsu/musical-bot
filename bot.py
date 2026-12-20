#!/usr/bin/env python3
"""
ミュージカル・ニュース自動ダイジェストBot

1. 設定したサイトからRSS/Atomを自動検出して取得（robots.txt を遵守）
2. 主要ミュージカル・主要カンパニーに関係する記事だけを抽出・重複除去・スコアリング
3. 要約文を作成（ANTHROPIC_API_KEY があれば Claude、なければテンプレート）
4. X / Bluesky に投稿（DRY_RUN=1 のときは表示のみ）
5. 既出記事と日次アーカイブを state/ archive/ に保存

依存ライブラリなし（Python 3.11+ 標準ライブラリのみ）。
"""
from __future__ import annotations

import base64
import datetime as dt
import difflib
import email.utils
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sys
import time
import tomllib
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, asdict
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
JST = dt.timezone(dt.timedelta(hours=9))
USER_AGENT = "MusicalDigestBot/1.0 (+https://github.com/; personal non-commercial digest)"


# ---------------------------------------------------------------- データ構造
@dataclass
class Item:
    title: str
    url: str
    source: str
    published: dt.datetime | None
    summary: str = ""
    score: float = 0.0
    tags: list[str] = field(default_factory=list)

    @property
    def uid(self) -> str:
        return hashlib.sha1(canonical_url(self.url).encode()).hexdigest()[:16]


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- HTTP（robots遵守・ホスト毎間隔）
class Fetcher:
    """robots.txt 遵守・ホストごとの間隔・429 で当該ホストを停止する取得器。"""

    # 負荷に敏感なサイトは間隔を広げる（秒）
    HOST_DELAY = {"t.pia.jp": 6.0, "l-tike.com": 4.0, "eplus.jp": 4.0}

    def __init__(self, delay_sec: float = 2.0, timeout: int = 20):
        self.delay = delay_sec
        self.timeout = timeout
        self._robots: dict[str, object] = {}
        self._last: dict[str, float] = {}
        self.blocked: set[str] = set()   # 429 を返したホスト（この実行中は以後アクセスしない）

    def _allowed(self, url: str) -> bool:
        p = urllib.parse.urlsplit(url)
        base = f"{p.scheme}://{p.netloc}"
        if base not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                raw = self._raw(base + "/robots.txt")
                rp.parse(raw.decode("utf-8", "replace").splitlines())
                self._robots[base] = rp
            except urllib.error.HTTPError as e:
                # RFC 9309 2.3.1: 4xx は「制限なし」、5xx は「全面禁止」とみなす
                self._robots[base] = "open" if 400 <= e.code < 500 else None
                log(f"  [robots] {base}/robots.txt → HTTP {e.code}（{'制限なし扱い' if 400 <= e.code < 500 else '全面禁止扱い'}）")
            except Exception as e:
                self._robots[base] = None
                log(f"  [robots] {base}/robots.txt 取得失敗 {e}（全面禁止扱い）")
        rp = self._robots[base]
        if rp == "open":
            return True
        if rp is None:
            return False
        return rp.can_fetch(USER_AGENT, url)  # type: ignore[union-attr]

    def _raw(self, url: str, headers: dict | None = None) -> bytes:
        host = urllib.parse.urlsplit(url).netloc
        delay = self.HOST_DELAY.get(host, self.delay)
        wait = delay - (time.time() - self._last.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "ja", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.read(5_000_000)
        finally:
            self._last[host] = time.time()

    def get(self, url: str, headers: dict | None = None) -> bytes | None:
        host = urllib.parse.urlsplit(url).netloc
        if host in self.blocked:
            return None
        if not self._allowed(url):
            log(f"  [robots] 取得禁止のためスキップ: {url}")
            return None
        try:
            return self._raw(url, headers=headers)
        except urllib.error.HTTPError as e:
            if e.code in (502, 503, 504):
                # 一時的な過負荷: 20秒待って1回だけ再試行
                time.sleep(20)
                try:
                    return self._raw(url, headers=headers)
                except Exception as e2:
                    log(f"  [error] {url}: 再試行も失敗 {e2}")
                    return None
            if e.code == 429:
                self.blocked.add(host)
                log(f"  [429] {host} がアクセス過多を返したため、この実行では以後アクセスしません")
            else:
                log(f"  [error] {url}: HTTP {e.code}")
            return None
        except Exception as e:
            log(f"  [error] {url}: {e}")
            return None


# ---------------------------------------------------------------- フィード自動検出
class _FeedLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.feeds: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        a = dict(attrs)
        if "alternate" in (a.get("rel") or "").lower() and (a.get("type") or "").lower() in (
            "application/rss+xml", "application/atom+xml", "application/rdf+xml"):
            if a.get("href"):
                self.feeds.append(a["href"])


def discover_feeds(fetcher: Fetcher, page_url: str) -> list[str]:
    body = fetcher.get(page_url)
    if not body:
        return []
    p = _FeedLinkParser()
    try:
        p.feed(body.decode("utf-8", "replace"))
    except Exception:
        return []
    return [urllib.parse.urljoin(page_url, h) for h in p.feeds]


# ---------------------------------------------------------------- フィード解析（RSS2 / RSS1.0(RDF) / Atom）
def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _text(el) -> str:
    return (el.text or "").strip() if el is not None else ""


def _parse_date(s: str) -> dt.datetime | None:
    s = s.strip()
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s)
    except Exception:
        try:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=JST)
    return d


def clean_html(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def parse_feed(data: bytes, source: str) -> list[Item]:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        log(f"  [parse] {source}: {e}")
        return []
    items: list[Item] = []
    for el in root.iter():
        name = _strip_ns(el.tag)
        if name not in ("item", "entry"):
            continue
        f = {_strip_ns(c.tag): c for c in el}
        title = clean_html(_text(f.get("title")))
        link = ""
        if "link" in f:
            link_el = f["link"]
            link = link_el.get("href") or _text(link_el)
            # Atomは複数linkがありうる: alternate優先
            for c in el:
                if _strip_ns(c.tag) == "link" and c.get("rel", "alternate") == "alternate" and c.get("href"):
                    link = c.get("href")
                    break
        # 注意: 子を持たない Element は bool で偽になるため `or` で繋がない
        date_el = next((f[k] for k in ("pubDate", "published", "updated", "date") if k in f), None)
        desc_el = next((f[k] for k in ("description", "summary", "content", "encoded") if k in f), None)
        if title and link:
            items.append(Item(title=title, url=link.strip(), source=source,
                              published=_parse_date(_text(date_el)),
                              summary=clean_html(_text(desc_el))[:300]))
    return items


# ---------------------------------------------------------------- 抽出・重複除去・スコア
def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).lower()
    return re.sub(r"[\s「」『』【】()（）!！?？・、。,.〜~\-—:：]", "", s)


def canonical_url(u: str) -> str:
    p = urllib.parse.urlsplit(u)
    q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query) if not k.startswith(("utm_", "fbclid", "gclid"))]
    return urllib.parse.urlunsplit((p.scheme, p.netloc.lower(), p.path.rstrip("/"), urllib.parse.urlencode(q), ""))


def classify_and_score(it: Item, cfg: dict) -> bool:
    """関連記事なら True。score と tags を設定する。"""
    f = cfg["filter"]
    text = norm(it.title + " " + it.summary)
    title_n = norm(it.title)
    if any(norm(x) in title_n for x in f.get("exclude", [])):
        return False
    hits_show = [w for w in f["watchlist"] if norm(w) in text]
    hits_comp = [w for w in f["companies"] if norm(w) in text]
    is_musical = any(norm(k) in text for k in f["keywords"])
    if not (hits_show or (is_musical and hits_comp) or (is_musical and f.get("allow_generic", True))):
        return False
    score = 0.0
    score += 3 * min(len(hits_show), 2)
    score += 2 if hits_comp else 0
    score += 1 if is_musical else 0
    for cat, words in cfg["categories"].items():
        if any(norm(w) in title_n for w in words):
            it.tags.append(cat)
            score += cfg["category_weight"].get(cat, 1)
    if it.published:
        age_h = (dt.datetime.now(dt.timezone.utc) - it.published).total_seconds() / 3600
        score += max(0, 1 - age_h / 48)  # 新しいほど最大+1
    it.score = score
    it.tags = list(dict.fromkeys(hits_show[:2] + it.tags))
    return True


def dedupe(items: list[Item], seen: set[str]) -> list[Item]:
    out: list[Item] = []
    for it in sorted(items, key=lambda x: -x.score):
        if it.uid in seen:
            continue
        nt = norm(it.title)
        if any(difflib.SequenceMatcher(None, nt, norm(o.title)).ratio() > 0.75 for o in out):
            continue
        out.append(it)
    return out


# ---------------------------------------------------------------- 文字数（X の重み付きカウント）
def x_weight(text: str) -> int:
    """X の weightedLength 近似: URL=23、Latin等=1、CJK等=2。上限 280。"""
    n = 0
    for part in re.split(r"(https?://\S+)", text):
        if re.match(r"https?://", part):
            n += 23
            continue
        for ch in part:
            cp = ord(ch)
            if (cp <= 0x10FF or 0x2000 <= cp <= 0x200D or 0x2010 <= cp <= 0x201F
                    or 0x2032 <= cp <= 0x2037):
                n += 1
            else:
                n += 2
    return n


def shorten(s: str, max_chars: int) -> str:
    return s if len(s) <= max_chars else s[: max_chars - 1] + "…"


# ---------------------------------------------------------------- 要約（Claude API 任意）
def summarize_with_claude(items: list[Item], cfg: dict) -> list[str] | None:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    lines = "\n".join(f"{i+1}. 見出し: {it.title}\n   概要: {it.summary[:200]}" for i, it in enumerate(items))
    prompt = (
        "以下は日本のミュージカル関連ニュースの見出しと概要です。SNS投稿用に、各記事を1行ずつ、"
        f"全角{cfg['post']['line_max_chars']}字以内の日本語で要約してください。\n"
        "規則: 事実のみ。見出し・概要にない情報や推測は書かない。原文の文章をそのまま写さず言い換える。"
        "作品名は『』で囲む。絵文字・ハッシュタグは使わない。\n"
        '出力は JSON 配列のみ（例: ["…","…"]）。要素数は記事数と同じ。\n\n' + lines
    )
    body = json.dumps({
        "model": cfg["llm"]["model"],
        "max_tokens": 800,
        "messages": [{"role": "user", "content": prompt}],
    }).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.loads(r.read())
        text = "".join(b.get("text", "") for b in res.get("content", []))
        arr = json.loads(re.search(r"\[.*\]", text, re.S).group(0))
        if len(arr) != len(items):
            raise ValueError("要素数不一致")
        mx = cfg["post"]["line_max_chars"]
        return [shorten(str(s).strip(), mx) for s in arr]
    except Exception as e:
        log(f"  [llm] 要約失敗、テンプレートにフォールバック: {e}")
        return None


def template_lines(items: list[Item], cfg: dict) -> list[str]:
    mx = cfg["post"]["line_max_chars"]
    return [shorten(re.sub(r"\s+", " ", it.title), mx) for it in items]


# ---------------------------------------------------------------- 投稿文の組み立て
def build_x_text(lines: list[str], items: list[Item], cfg: dict, today: dt.date) -> str:
    head = cfg["post"]["header"].format(m=today.month, d=today.day)
    tail = cfg["post"].get("footer", "")
    with_url = cfg["x"].get("include_url", False)
    body: list[str] = []
    for i, ln in enumerate(lines):
        cand = f"・{ln}"
        if with_url and i == 0:
            cand += f"\n{items[0].url}"
        trial = "\n".join([head, *body, cand, tail]).strip()
        if x_weight(trial) > 280:
            break
        body.append(cand)
    return "\n".join([head, *body, tail]).strip()


def build_bsky_post(lines: list[str], items: list[Item], cfg: dict, today: dt.date) -> tuple[str, list[dict]]:
    """Bluesky: 各行末の「記事」にリンクを張る（facet）。300 grapheme 以内。"""
    head = cfg["post"]["header"].format(m=today.month, d=today.day)
    text = head
    facets = []
    for ln, it in zip(lines, items):
        add = f"\n・{ln} →記事"
        if len(text + add) > 295:
            break
        start = len((text + add[:-2]).encode("utf-8"))
        text += add
        facets.append({
            "index": {"byteStart": start, "byteEnd": len(text.encode("utf-8"))},
            "features": [{"$type": "app.bsky.richtext.facet#link", "uri": it.url}],
        })
    return text, facets


# ---------------------------------------------------------------- 投稿：X（OAuth 1.0a ユーザーコンテキスト）
def _pct(s: str) -> str:
    return urllib.parse.quote(s, safe="~")


def oauth1_header(method: str, url: str, ck: str, cs: str, at: str, ats: str,
                  extra_params: dict | None = None, nonce: str | None = None, ts: str | None = None) -> str:
    """OAuth 1.0a HMAC-SHA1。JSONボディは署名対象外なので extra_params は通常空。"""
    oauth = {
        "oauth_consumer_key": ck, "oauth_nonce": nonce or secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1", "oauth_timestamp": ts or str(int(time.time())),
        "oauth_token": at, "oauth_version": "1.0",
    }
    allp = {**oauth, **(extra_params or {})}
    param_str = "&".join(f"{_pct(k)}={_pct(v)}" for k, v in sorted(allp.items()))
    base = "&".join([method.upper(), _pct(url), _pct(param_str)])
    sig = base64.b64encode(hmac.new(f"{_pct(cs)}&{_pct(ats)}".encode(), base.encode(), "sha1").digest()).decode()
    oauth["oauth_signature"] = sig
    return "OAuth " + ", ".join(f'{_pct(k)}="{_pct(v)}"' for k, v in sorted(oauth.items()))


def post_to_x(text: str) -> str:
    url = "https://api.x.com/2/tweets"
    auth = oauth1_header("POST", url, os.environ["X_API_KEY"], os.environ["X_API_SECRET"],
                         os.environ["X_ACCESS_TOKEN"], os.environ["X_ACCESS_TOKEN_SECRET"])
    req = urllib.request.Request(url, data=json.dumps({"text": text}).encode(), method="POST",
                                 headers={"Authorization": auth, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())["data"]["id"]


# ---------------------------------------------------------------- 投稿：Bluesky（AT Protocol）
def post_to_bluesky(text: str, facets: list[dict]) -> str:
    pds = os.environ.get("BSKY_PDS", "https://bsky.social")

    def xrpc(method, payload, token=None):
        h = {"Content-Type": "application/json"}
        if token:
            h["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(f"{pds}/xrpc/{method}", data=json.dumps(payload).encode(), headers=h)
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    s = xrpc("com.atproto.server.createSession",
             {"identifier": os.environ["BSKY_HANDLE"], "password": os.environ["BSKY_APP_PASSWORD"]})
    rec = {"$type": "app.bsky.feed.post", "text": text, "langs": ["ja"], "facets": facets,
           "createdAt": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")}
    res = xrpc("com.atproto.repo.createRecord",
               {"repo": s["did"], "collection": "app.bsky.feed.post", "record": rec}, s["accessJwt"])
    return res["uri"]


# ---------------------------------------------------------------- 状態保存
STATE = ROOT / "state" / "seen.json"


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text("utf-8"))
    return {"seen": {}, "x_posts": {}}


def save_state(st: dict, keep_days: int = 60):
    cutoff = (dt.datetime.now(JST) - dt.timedelta(days=keep_days)).date().isoformat()
    st["seen"] = {k: v for k, v in st["seen"].items() if v >= cutoff}
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1, sort_keys=True), "utf-8")


# ---------------------------------------------------------------- メイン
def collect(cfg: dict, fetcher: Fetcher) -> list[Item]:
    items: list[Item] = []
    for src in cfg["sources"]:
        name = src["name"]
        feeds = list(src.get("feeds", []))
        if not feeds and src.get("site"):
            feeds = discover_feeds(fetcher, src["site"])[:2]
            if not feeds:
                log(f"  [discover] {name}: RSSが見つからないためスキップ")
        for fu in feeds:
            data = fetcher.get(fu)
            if data:
                got = parse_feed(data, name)
                log(f"  {name}: {len(got)}件 ({fu})")
                items += got
    return items


def run(cfg: dict, dry_run: bool, feed_files: list[str] | None = None) -> dict:
    now = dt.datetime.now(JST)
    st = load_state()
    if feed_files:  # テスト・オフライン用
        items = [i for f in feed_files for i in parse_feed(Path(f).read_bytes(), Path(f).stem)]
    else:
        items = collect(cfg, Fetcher(cfg["fetch"]["delay_sec"]))

    window = dt.timedelta(hours=cfg["fetch"]["window_hours"])
    fresh = [i for i in items if i.published is None or now - i.published <= window]
    relevant = [i for i in fresh if classify_and_score(i, cfg)]
    picked = dedupe(relevant, set(st["seen"]))[: cfg["post"]["max_items"]]
    log(f"取得 {len(items)} → 期間内 {len(fresh)} → 関連 {len(relevant)} → 採用 {len(picked)}")

    result = {"date": now.date().isoformat(), "items": [asdict(i) | {"published": i.published.isoformat() if i.published else None} for i in picked]}
    if len(picked) < cfg["post"]["min_items"]:
        log("採用件数が下限未満のため投稿しません")
        return result

    lines = summarize_with_claude(picked, cfg) or template_lines(picked, cfg)
    today = now.date()
    x_text = build_x_text(lines, picked, cfg, today)
    bsky_text, facets = build_bsky_post(lines, picked, cfg, today)
    result |= {"x_text": x_text, "x_weight": x_weight(x_text), "bsky_text": bsky_text}

    print("===== X =====\n" + x_text + f"\n(weight {x_weight(x_text)}/280)")
    print("===== Bluesky =====\n" + bsky_text)

    if not dry_run:
        month = now.strftime("%Y-%m")
        if cfg["x"]["enabled"]:
            used = st["x_posts"].get(month, 0)
            if used >= cfg["x"]["monthly_cap"]:
                log(f"X: 今月の上限 {cfg['x']['monthly_cap']} 件に達したため投稿しません")
            else:
                result["x_id"] = post_to_x(x_text)
                st["x_posts"][month] = used + 1
                log(f"X 投稿完了: {result['x_id']}")
        if cfg["bluesky"]["enabled"]:
            result["bsky_uri"] = post_to_bluesky(bsky_text, facets)
            log(f"Bluesky 投稿完了: {result['bsky_uri']}")
        for i in picked:
            st["seen"][i.uid] = today.isoformat()
        save_state(st)

    arc = ROOT / "archive" / f"{today.isoformat()}.json"
    arc.parent.mkdir(exist_ok=True)
    arc.write_text(json.dumps(result, ensure_ascii=False, indent=1), "utf-8")
    return result


def main():
    import argparse
    ap = argparse.ArgumentParser(description="ミュージカル・ニュース自動ダイジェスト")
    ap.add_argument("--config", default=str(ROOT / "config.toml"))
    ap.add_argument("--dry-run", action="store_true", help="投稿せず表示のみ（DRY_RUN=1 と同じ）")
    ap.add_argument("--feed-file", action="append", help="ローカルのRSSファイルで試す（複数可）")
    a = ap.parse_args()
    cfg = tomllib.loads(Path(a.config).read_text("utf-8"))
    dry = a.dry_run or os.environ.get("DRY_RUN", "1") == "1"
    run(cfg, dry, a.feed_file)


if __name__ == "__main__":
    main()
