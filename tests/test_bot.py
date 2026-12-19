"""オフラインテスト: python3 -m unittest discover tests"""
import datetime as dt
import email.utils
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bot  # noqa: E402

CFG = tomllib.loads((ROOT / "config.toml").read_text("utf-8"))
NOW = dt.datetime.now(dt.timezone.utc)


def rss(items):
    body = "".join(
        f"<item><title>{t}</title><link>{u}</link><pubDate>{email.utils.format_datetime(d)}</pubDate>"
        f"<description>{s}</description></item>" for t, u, d, s in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'.encode()


def atom(items):
    body = "".join(
        f'<entry><title>{t}</title><link rel="alternate" href="{u}"/><updated>{d.isoformat()}</updated>'
        f"<summary>{s}</summary></entry>" for t, u, d, s in items)
    return f'<feed xmlns="http://www.w3.org/2005/Atom"><title>y</title>{body}</feed>'.encode()


SAMPLE = [
    ("劇団四季、新作ミュージカル上演決定 2027年秋に開幕", "https://ex.com/a?utm_source=x", NOW - dt.timedelta(hours=2), "劇団四季が新作を発表"),
    ("ミュージカル「レ・ミゼラブル」2027年公演のキャスト発表", "https://ex.com/b", NOW - dt.timedelta(hours=5), "帝国劇場ほか"),
    ("落語会のお知らせ", "https://ex.com/c", NOW - dt.timedelta(hours=1), "寄席"),
    ("俳優某さん死去 ミュージカルで活躍", "https://ex.com/d", NOW - dt.timedelta(hours=1), ""),
    ("ミュージカル『エリザベート』チケット一般発売日決定", "https://ex.com/e", NOW - dt.timedelta(days=5), "古い記事"),
]
DUP = [("劇団四季 新作ミュージカルの上演が決定、2027年秋開幕", "https://other.com/x", NOW - dt.timedelta(hours=3), "")]


class T(unittest.TestCase):
    def test_parse_rss_and_atom(self):
        self.assertEqual(len(bot.parse_feed(rss(SAMPLE), "s")), 5)
        a = bot.parse_feed(atom(SAMPLE[:2]), "s")
        self.assertEqual(a[0].url, "https://ex.com/a?utm_source=x")
        self.assertIsNotNone(a[0].published)

    def test_filter_dedupe(self):
        items = bot.parse_feed(rss(SAMPLE), "s") + bot.parse_feed(rss(DUP), "t")
        rel = [i for i in items if bot.classify_and_score(i, CFG)]
        titles = [i.title for i in rel]
        self.assertNotIn("落語会のお知らせ", titles)
        self.assertFalse(any("死去" in t for t in titles))
        picked = bot.dedupe(rel, set())
        self.assertEqual(sum("劇団四季" in i.title for i in picked), 1)  # 類似見出しは1本に

    def test_canonical(self):
        self.assertEqual(bot.canonical_url("https://EX.com/a/?utm_source=x&id=1"), "https://ex.com/a?id=1")

    def test_x_length(self):
        self.assertEqual(bot.x_weight("あいう"), 6)
        self.assertEqual(bot.x_weight("ab https://example.com/very/long"), 3 + 23)
        lines = ["あ" * 38] * 5
        items = bot.parse_feed(rss(SAMPLE), "s")[:5]
        txt = bot.build_x_text(lines, items, CFG, dt.date(2026, 12, 20))
        self.assertLessEqual(bot.x_weight(txt), 280)

    def test_bsky_facets(self):
        items = bot.parse_feed(rss(SAMPLE), "s")[:2]
        text, facets = bot.build_bsky_post(["要約1", "要約2"], items, CFG, dt.date(2026, 12, 20))
        b = text.encode()
        for f in facets:
            self.assertEqual(b[f["index"]["byteStart"]:f["index"]["byteEnd"]].decode(), "記事")
        self.assertLessEqual(len(text), 300)

    def test_oauth_signature_known_vector(self):
        # X(旧Twitter)公式ドキュメント「Creating a signature」の例で署名が一致すること
        h = bot.oauth1_header(
            "POST", "https://api.twitter.com/1.1/statuses/update.json",
            ck="xvz1evFS4wEEPTGEFPHBog", cs="kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw",
            at="370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb",
            ats="LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE",
            extra_params={"include_entities": "true", "status": "Hello Ladies + Gentlemen, a signed OAuth request!"},
            nonce="kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg", ts="1318622958")
        self.assertIn('oauth_signature="hCtSmYh%2BiHYCEqBWrE7C7hYmtUk%3D"', h)

    def test_end_to_end_dry_run(self):
        tmp = ROOT / "tests" / "fixtures"
        tmp.mkdir(exist_ok=True)
        (tmp / "media.xml").write_bytes(rss(SAMPLE))
        (tmp / "official.xml").write_bytes(atom(DUP))
        res = bot.run(CFG, dry_run=True, feed_files=[str(tmp / "media.xml"), str(tmp / "official.xml")])
        self.assertEqual(len(res["items"]), 2)
        self.assertLessEqual(res["x_weight"], 280)


if __name__ == "__main__":
    unittest.main()
