"""長期スケジュールのオフラインテスト（東宝ラインナップ・四季・e+ の実データ断片を使用）"""
import datetime as dt
import json
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import schedule as sc  # noqa: E402
import ticket_watch as tw  # noqa: E402

FX = ROOT / "tests" / "fixtures"
CFG = tomllib.loads((ROOT / "config.toml").read_text("utf-8"))
TODAY = dt.date(2026, 12, 20)
IDX = sc.TheaterIndex(CFG["schedule"]["theaters"])


class Period(unittest.TestCase):
    def p(self, s):
        return sc.parse_period(s, TODAY)

    def test_day(self):
        self.assertEqual(self.p("2027年3月9日～28日"), (dt.date(2027, 3, 9), dt.date(2027, 3, 28), "day"))
        self.assertEqual(self.p("2026年12月19日～2027年1月5日"), (dt.date(2026, 12, 19), dt.date(2027, 1, 5), "day"))
        self.assertEqual(self.p("2027年2月10日～3月27日"), (dt.date(2027, 2, 10), dt.date(2027, 3, 27), "day"))
        self.assertEqual(self.p("2027年7月17日・18日"), (dt.date(2027, 7, 17), dt.date(2027, 7, 18), "day"))
        self.assertEqual(self.p("上演中～2026年12月27日(日)")[1:], (dt.date(2026, 12, 27), "day"))

    def test_vague(self):
        self.assertEqual(self.p("2027年10・11月上演決定！"), (dt.date(2027, 10, 1), dt.date(2027, 11, 30), "month"))
        self.assertEqual(self.p("2027年4月上演決定！"), (dt.date(2027, 4, 1), dt.date(2027, 4, 30), "month"))
        self.assertEqual(self.p("2027年夏上演決定！"), (dt.date(2027, 6, 1), dt.date(2027, 8, 31), "season"))
        self.assertEqual(self.p("2028年冬上演"), (dt.date(2028, 12, 1), dt.date(2029, 2, 28), "season"))
        self.assertIsNone(self.p("全国ツアー中！"))


class Sources(unittest.TestCase):
    def test_theater_index(self):
        self.assertEqual(IDX.find("EXシアター有明"), "EX THEATER ARIAKE")
        self.assertEqual(IDX.find("赤坂ACTシアター"), "TBS赤坂ACTシアター")
        self.assertEqual(IDX.find("東京芸術劇場 プレイハウス"), "東京芸術劇場 プレイハウス")
        self.assertEqual(IDX.find("ＪＲ東日本四季劇場［春］（浜松町・竹芝）"), "JR東日本四季劇場［春］")
        self.assertIsNone(IDX.find("東京ガーデンシアター"))

    def test_toho(self):
        items = json.loads((FX / "schedule" / "toho_lineup.json").read_text("utf-8"))
        runs = {r.title: r for r in sc.parse_toho(items, IDX, TODAY)}
        self.assertEqual(runs["ミュージカル『レ・ミゼラブル』"].precision, "month")
        self.assertEqual(runs["ミュージカル『レ・ミゼラブル』"].theater, "東急シアターオーブ")
        self.assertEqual(runs["ムーラン・ルージュ!ザ・ミュージカル"].precision, "season")
        self.assertEqual(runs["ミュージカル『ジョジョの奇妙な冒険 ファントムブラッド』"].theater, "TBS赤坂ACTシアター")
        self.assertEqual(runs["Naoto Kaiho Concert『ever after』"].end, dt.date(2027, 1, 5))
        self.assertIn("一般前売開始", runs["ミュージカル『モーツァルト!』"].note)
        self.assertEqual(runs["夫婦漫才"].theater, "THEATRE 1010")
        self.assertNotIn("舞台『千と千尋の神隠し』", runs)        # ツアー中・劇場なし
        self.assertNotIn("『野田秀樹のから騒ぎ』", runs)           # 劇場未発表
        self.assertNotIn("Endless SHOCK Memories -CONTINUE-", runs)  # 対象外の劇場のみ

    def test_shiki(self):
        data = json.loads((FX / "tickets" / "shiki_stage_list.json").read_text("utf-8"))
        runs = sc.shiki_runs(data, IDX)
        self.assertEqual([(r.theater, r.title) for r in runs if r.title == "ライオンキング"], [("有明四季劇場", "ライオンキング")])
        self.assertTrue(any(r.title == "エルコスの祈り" and r.theater == "自由劇場" for r in runs))

    def test_eplus_and_merge(self):
        perfs = tw.parse_eplus_list((FX / "tickets" / "eplus_list.html").read_text("utf-8"), require_venue=False, keep_lottery=True)
        ep = sc.eplus_runs([p for p in perfs if "ラ･カージュ" in p.title], "日生劇場", 3)
        self.assertEqual(len(ep), 1)                     # ミュージカルなので1公演回でも残す
        items = json.loads((FX / "schedule" / "toho_lineup.json").read_text("utf-8"))
        merged = sc.merge(ep + sc.parse_toho(items, IDX, TODAY))
        lac = [r for r in merged if r.theater == "日生劇場" and "カージュ" in r.title]
        self.assertEqual(len(lac), 1)                    # e+ と東宝を1本に統合
        self.assertEqual(lac[0].producer, "toho")
        self.assertEqual(lac[0].source, {"e+", "東宝"})
        self.assertEqual(lac[0].start, dt.date(2026, 12, 9))

    def test_render(self):
        items = json.loads((FX / "schedule" / "toho_lineup.json").read_text("utf-8"))
        shiki = json.loads((FX / "tickets" / "shiki_stage_list.json").read_text("utf-8"))
        runs = sc.merge(sc.parse_toho(items, IDX, TODAY) + sc.shiki_runs(shiki, IDX))
        data = sc.build(CFG, runs, TODAY, dt.datetime(2026, 12, 20, 8, 0))
        self.assertEqual(data["start"], "2026-12-01")
        self.assertGreaterEqual(data["end"], "2027-12-01")
        self.assertTrue(any(r["p"] == "closed" and r["t"] == "帝国劇場" for r in data["runs"]))
        page = sc.render(data)
        self.assertNotIn("/*__DATA__*/", page)
        self.assertIn("レ・ミゼラブル", page)


if __name__ == "__main__":
    unittest.main()
