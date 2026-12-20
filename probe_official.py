"""劇場公式サイトの一覧ページを試し取りする調査用スクリプト（手動実行のみ）。"""
import datetime as dt
import re
import sys
import urllib.parse

import bot
import schedule as sc

CANDIDATES = {
    "日生劇場": ["https://www.nissaytheatre.or.jp/schedule/", "https://www.nissaytheatre.or.jp/"],
    "明治座": ["https://www.meijiza.co.jp/lineup/", "https://www.meijiza.co.jp/"],
    "東急シアターオーブ": ["https://theatre-orb.com/lineup/", "https://theatre-orb.com/"],
    "EX THEATER ARIAKE": ["https://tdp.tv-asahi.co.jp/theater/event/"],
    "TBS赤坂ACTシアター": ["https://www.tbs.co.jp/act/event/", "https://www.tbs.co.jp/act/"],
    "東京建物ブリリアホール": ["https://toshima-theatre.jp/event/", "https://toshima-theatre.jp/"],
    "東京国際フォーラム ホールC": ["https://www.t-i-forum.co.jp/visitors/event/", "https://www.t-i-forum.co.jp/"],
    "Kanadevia Hall": ["https://www.tokyo-dome.co.jp/hall/event/", "https://www.tokyo-dome.co.jp/hall/"],
    "日本青年館ホール": ["https://www.nippon-seinenkan.or.jp/hall/", "https://www.nippon-seinenkan.or.jp/"],
    "新国立劇場": ["https://www.nntt.jac.go.jp/play/", "https://www.nntt.jac.go.jp/"],
    "東京芸術劇場": ["https://www.geigeki.jp/performance/", "https://www.geigeki.jp/"],
    "THEATER MILANO-Za": ["https://www.tokyu-kabukicho-tower.jp/milano-za/", "https://www.tokyu-kabukicho-tower.jp/"],
    "サンシャイン劇場": ["https://www.sunshine-theatre.co.jp/schedule/", "https://www.sunshine-theatre.co.jp/"],
    "シアターH": ["https://theater-h.jp/schedule/", "https://theater-h.jp/"],
    "天王洲 銀河劇場": ["https://www.gingeki.jp/schedule/", "https://www.gingeki.jp/"],
    "IMM THEATER": ["https://imm-theater.jp/schedule/", "https://imm-theater.jp/"],
    "ヒューリックホール東京": ["https://www.hulic-hall.com/schedule/", "https://www.hulic-hall.com/"],
    "THEATRE 1010": ["https://www.t1010.jp/", "https://www.t1010.jp/schedule/"],
    "PARCO劇場": ["https://stage.parco.jp/program/", "https://stage.parco.jp/"],
    "よみうり大手町ホール": ["https://yomiuri-otemachi-hall.jp/event/", "https://yomiuri-otemachi-hall.jp/"],
    "三越劇場": ["https://www.mistore.jp/store/nihombashi/shops/culture/theater.html", "https://www.mitsukoshi.mistore.jp/nihombashi.html"],
    "紀伊國屋サザンシアター": ["https://www.kinokuniya.co.jp/c/label/20130314100030.html", "https://www.kinokuniya.co.jp/"],
    "博品館劇場": ["https://www.hakuhinkan.co.jp/theater/", "https://www.hakuhinkan.co.jp/"],
    "東京芸術劇場 シアターウエスト": [],
    "梅田芸術劇場": ["https://www.umegei.com/schedule/", "https://www.umegei.com/"],
    "SkyシアターMBS": ["https://skytheater-mbs.jp/schedule/", "https://skytheater-mbs.jp/"],
    "新歌舞伎座": ["https://www.shinkabukiza.co.jp/perf_info/", "https://www.shinkabukiza.co.jp/"],
    "オリックス劇場": ["https://www.orixtheater.jp/schedule/", "https://www.orixtheater.jp/"],
    "愛知県芸術劇場": ["https://www-stage.aac.pref.aichi.jp/event/", "https://www-stage.aac.pref.aichi.jp/"],
    "ナゴヤ劇場 by PARCO": ["https://nagoya-theater.jp/"],
}
KEY = re.compile(r"schedule|lineup|line-up|event|calendar|program|perform|kouen|stage|公演|ラインナップ|スケジュール|カレンダー", re.I)


def main():
    today = dt.date.today()
    f = bot.Fetcher(2.0)
    only = sys.argv[1:]
    for name, urls in CANDIDATES.items():
        if only and name not in only:
            continue
        print(f"\n######## {name}")
        for u in urls:
            body = f.get(u)
            if not body:
                print(f"  {u}: 取得不可")
                continue
            page = body.decode("utf-8", "replace")
            runs = sc.parse_official_generic(page, name, today, u)
            fut = [r for r in runs if r.end >= today]
            print(f"  {u}: {len(page)}bytes / 予定 {len(fut)}件 / 最遠 {max((r.end for r in fut), default='-')}")
            for r in sorted(fut, key=lambda r: r.start)[:25]:
                print(f"     {r.start}〜{r.end} {r.precision:6} {r.title[:50]}")
            if len(fut) < 3:
                links = sorted({urllib.parse.urljoin(u, h) for h, t in re.findall(r'<a[^>]+href="([^"#]+)"[^>]*>([\s\S]*?)</a>', page)
                                if KEY.search(h) or KEY.search(t)})
                for l in links[:25]:
                    print(f"     link: {l}")
            if len(fut) >= 3:
                break


if __name__ == "__main__":
    main()
