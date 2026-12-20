"""指定URLの生HTMLのうち、未来の日付付近を抜き出して表示する調査用スクリプト。"""
import re
import sys

import bot

URLS = [u for u in sys.argv[1:]]


def main():
    f = bot.Fetcher(2.0)
    for u in URLS:
        body = f.get(u)
        print(f"\n######## {u}  {'取得不可' if not body else str(len(body)) + 'bytes'}")
        if not body:
            continue
        h = body.decode("utf-8", "replace")
        h = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>|<svg[\s\S]*?</svg>", "", h)
        h = re.sub(r"\s+", " ", h)
        hits = [m.start() for m in re.finditer(r"2027|2026[年/.]12", h)]
        shown = -10**9
        n = 0
        for i in hits:
            if i - shown < 1200:
                continue
            print(f"--- @{i}\n{h[max(0, i - 700):i + 500]}")
            shown = i
            n += 1
            if n >= 3:
                break
        api = sorted(set(re.findall(r"""["'](/[^"' ]*?\.(?:json|php)[^"' ]*|https?://[^"' ]*?\.(?:json)[^"' ]*)["']""", body.decode("utf-8", "replace"))))
        if api:
            print("API候補:", api[:10])


if __name__ == "__main__":
    main()
