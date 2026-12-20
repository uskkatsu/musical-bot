"""config.toml の劇場公式取得だけを試す調査用スクリプト。"""
import datetime as dt
import sys
import tomllib
from pathlib import Path

import bot
import schedule as sc

cfg = tomllib.loads((Path(__file__).parent / "config.toml").read_text("utf-8"))
f = bot.Fetcher(2.0)
today = dt.date.today()
for t in cfg["schedule"]["theaters"]:
    if sys.argv[1:] and t["name"] not in sys.argv[1:]:
        continue
    try:
        got = sc.fetch_official(f, t, today, sc.TheaterIndex(cfg["schedule"]["theaters"]))
    except Exception as e:
        print(f"## {t['name']}: 失敗 {e!r}")
        continue
    if got is None:
        continue
    print(f"## {t['name']}: {len(got)}件")
    for r in sorted(got, key=lambda r: (r.theater, r.start)):
        print(f"   {r.theater[:12]:12} {r.start}〜{r.end} {r.precision:6} {r.title[:50]}")
