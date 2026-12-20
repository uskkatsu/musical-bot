"""販売状況モジュールのオフラインテスト（2026-12-20 に各サイトから採取したHTML/JSONの断片を使用）"""
import datetime as dt
import json
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bot  # noqa: E402
import ticket_watch as tw  # noqa: E402

FX = ROOT / "tests" / "fixtures" / "tickets"
CFG = tomllib.loads((ROOT / "config.toml").read_text("utf-8"))
START = dt.date(2026, 12, 20)


def rd(name):
    return (FX / name).read_text("utf-8")


class Parsers(unittest.TestCase):
    def test_eplus(self):
        ps = tw.parse_eplus_list(rd("eplus_list.html"))
        self.assertEqual(len(ps), 5)
        p = ps[0]
        self.assertEqual((p.date, p.time, p.status, p.venue), (dt.date(2026, 12, 24), "13:00", "soldout", "EX THEATER ARIAKE"))
        self.assertEqual(ps[1].status, "avail")
        self.assertEqual(ps[2].status, "before")
        self.assertEqual(ps[4].date, dt.date(2027, 1, 10))
        self.assertTrue(p.url.startswith("https://eplus.jp/sf/detail/"))

    def test_ltike(self):
        self.assertEqual(tw.parse_ltike_mids(rd("ltike_musical.html")), ["403416", "798031"])
        self.assertEqual(tw.parse_ltike_mids(rd("ltike_musical.html"), ("ミュージカル",)), ["798031"])
        links = tw.parse_ltike_order_links(rd("ltike_event.html"))
        self.assertEqual(len(links), 1)  # 同じ受付の端末違いは1本に
        self.assertIn("gLcode=37212&gPfKey=&gEntryMthd=01", links[0])
        ps = tw.parse_ltike_order(rd("ltike_order.html"), links[0])
        self.assertEqual([(p.date.day, p.status) for p in ps], [(20, "closed"), (23, "avail"), (24, "soldout")])
        self.assertEqual(ps[1].venue, "有明四季劇場")

    def test_pia(self):
        self.assertEqual(tw.parse_pia_bundles(rd("pia_musical.html")), ["b2670259", "b2671031"])
        urls = tw.parse_pia_event(rd("pia_event.html"), dt.date(2027, 1, 7), 7)
        self.assertEqual(urls, ["https://t.pia.jp/pia/ticketInformation.do?eventCd=2624702&rlsCd=001"])  # 抽選終了と期間外は除外
        ps = tw.parse_pia_ticketinfo(rd("pia_ticketinfo.html"), urls[0])
        self.assertEqual([(p.date.day, p.time, p.status) for p in ps],
                         [(8, "18:00", "avail"), (9, "18:00", "few"), (10, "13:00", "soldout")])
        self.assertEqual(ps[0].title, "ミュージカル『ファインディング・ネバーランド』")
        self.assertEqual(ps[0].venue, "日生劇場")

    def test_shiki(self):
        stages = tw.parse_shiki_stages(json.loads(rd("shiki_stage_list.json")), START, 7)
        self.assertEqual([s["enmoku_id"] for s in stages], ["0057"])  # 期間外・全国ツアー・重複を除外
        ps = tw.parse_shiki_calendar(json.loads(rd("shiki_calendar_202612.json")), stages[0])
        got = {(p.date.day, p.time): p.status for p in ps}
        self.assertEqual(got[(23, "13:30")], "avail")
        self.assertEqual(got[(24, "13:30")], "soldout")   # 車いすスペース以外売り切れ
        self.assertEqual(got[(25, "13:30")], "few")
        self.assertNotIn((26, "17:30"), got)               # 貸切
        self.assertNotIn(21, [d for d, _ in got])          # 休演


class EplusStatus(unittest.TestCase):
    def test_text_wins(self):
        self.assertEqual(tw.eplus_status("accepting", "予定枚数終了"), "soldout")
        self.assertEqual(tw.eplus_status("end", "受付終了"), "closed")
        self.assertEqual(tw.eplus_status("accepting", "受付中"), "avail")


class Aggregate(unittest.TestCase):
    def perfs(self):
        lt = tw.parse_ltike_order(rd("ltike_order.html"), "https://l-tike.com/x")
        sk = tw.parse_shiki_calendar(json.loads(rd("shiki_calendar_202612.json")),
                                     tw.parse_shiki_stages(json.loads(rd("shiki_stage_list.json")), START, 7)[0])
        ep = tw.parse_eplus_list(rd("eplus_list.html"))
        return [p for p in lt + sk + ep if tw.in_window(p.date, START, 7)]

    def test_merge_across_sources(self):
        shows = tw.aggregate(self.perfs(), CFG["filter"]["watchlist"], {"ローチケ", "ぴあ", "劇団四季"})
        titles = [s.title for s in shows]
        self.assertIn("ライオンキング", titles)
        lk = shows[titles.index("ライオンキング")]
        # 12/24 はローチケ「予定枚数終了」・四季「車いす以外売切」→ なし。12/23 は両方あり → 取得元2つ
        self.assertEqual(lk.perfs[(dt.date(2026, 12, 24), "13:30")][0], "soldout")
        self.assertEqual(lk.perfs[(dt.date(2026, 12, 23), "13:30")][1], {"ローチケ", "劇団四季"})
        # e+ を全採用対象にしない設定なら、watchlist 外の作品は除外
        self.assertFalse(any("ワンダーランド" in t for t in titles))
        shows2 = tw.aggregate(self.perfs(), [], {"e+", "ローチケ", "劇団四季"}, ("コンサート",))
        self.assertTrue(any("ミー&マイガール" in s.title for s in shows2))

    def test_key_normalization(self):
        k = tw.show_key
        self.assertEqual(k("劇団四季『ライオンキング』"), k("劇団四季『ライオンキング　東京』"))
        self.assertEqual(k("ミュージカル「ミス･サイゴン」 静岡公演"), k("ミュージカル『ミス・サイゴン』"))
        self.assertEqual(k("Naoto Kaiho Concert “ever after”"), k("Naoto Kaiho Concert『ever after』"))
        self.assertEqual(tw.display_title("ニューイヤー・ミュージカル・コンサート 2027"), "ニューイヤー・ミュージカル・コンサート 2027")
        self.assertEqual(tw.display_title("MJ ザ・マイケル・ジャクソン・ミュージカル"), "MJ ザ・マイケル・ジャクソン・ミュージカル")
        self.assertEqual(tw.display_title("ミュージカル 南くんの恋人"), "南くんの恋人")

    def test_posts_fit(self):
        shows = tw.aggregate(self.perfs() * 1, CFG["filter"]["watchlist"] + ["ミー&マイガール"], {"ローチケ", "劇団四季"})
        x = tw.build_post(shows, START, 7, 280, None)
        self.assertTrue(x.startswith("【ミュージカル販売状況 12/20〜12/26】"))
        self.assertLessEqual(bot.x_weight(x), 280)
        self.assertIn("ライオンキング", x)
        b = tw.build_post(shows, START, 7, None, 300)
        self.assertLessEqual(len(b), 300)

    def test_run_offline(self):
        cfg = dict(CFG)
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            res = tw.run(cfg, dry_run=True, offline_perfs=self.perfs(), out_dir=Path(d))
            html = (Path(d) / "index.html").read_text("utf-8")
        self.assertGreaterEqual(res["shows"], 1)
        self.assertIn("ライオンキング", html)
        self.assertIn("劇場全体の残席を示すものではありません", html)


if __name__ == "__main__":
    unittest.main()
