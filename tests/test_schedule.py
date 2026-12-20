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
        self.assertEqual(self.p("2027年2月～6月"), (dt.date(2027, 2, 1), dt.date(2027, 6, 30), "month"))


class Sources(unittest.TestCase):
    def test_theater_index(self):
        self.assertEqual(IDX.find("EXシアター有明"), "EX THEATER ARIAKE")
        self.assertEqual(IDX.find("赤坂ACTシアター"), "TBS赤坂ACTシアター")
        self.assertEqual(IDX.find("東京芸術劇場 プレイハウス"), "東京芸術劇場 プレイハウス")
        self.assertEqual(IDX.find("ＪＲ東日本四季劇場［春］（浜松町・竹芝）"), "JR東日本四季劇場［春］")
        self.assertIsNone(sc.TheaterIndex(CFG["schedule"]["theaters"]).find("東京ガーデンシアター"))

    def test_toho(self):
        items = json.loads((FX / "schedule" / "toho_lineup.json").read_text("utf-8"))
        idx = sc.TheaterIndex(CFG["schedule"]["theaters"])
        runs = {r.title: r for r in sc.parse_toho(items, idx, TODAY)}
        self.assertEqual(runs["ミュージカル『レ・ミゼラブル』"].precision, "month")
        self.assertEqual(runs["ミュージカル『レ・ミゼラブル』"].theater, "東急シアターオーブ")
        self.assertEqual(runs["ムーラン・ルージュ!ザ・ミュージカル"].precision, "season")
        self.assertEqual(runs["ミュージカル『ジョジョの奇妙な冒険 ファントムブラッド』"].theater, "TBS赤坂ACTシアター")
        self.assertEqual(runs["Naoto Kaiho Concert『ever after』"].end, dt.date(2027, 1, 5))
        self.assertIn("一般前売開始", runs["ミュージカル『モーツァルト!』"].note)
        self.assertEqual(runs["夫婦漫才"].theater, "THEATRE 1010")
        self.assertNotIn("舞台『千と千尋の神隠し』", runs)        # ツアー中・劇場なし
        self.assertNotIn("『野田秀樹のから騒ぎ』", runs)           # 劇場未発表
        # 劇場リスト外でも、主催者が発表した東名阪の会場は新しい行として拾う
        self.assertEqual(runs["Endless SHOCK Memories -CONTINUE-"].theater, "東京国際フォーラム ホールA")
        self.assertIn("東京国際フォーラム ホールA", idx.extra)

    def test_horipro(self):
        page = ('<li class="lineup__unit"> <a class="lineup__link" href="https://horipro-stage.jp/stage/jacktheripper2026/">'
                '<div class="lineup__info"> <h3 class="lineup__title">ミュージカル『ジャック・ザ・リッパー』</h3> <p class="lineup__period"> '
                '【埼玉】2026年12月17日(木)～21日(月)<br />【東京】2027年1月29日(金)〜2月7日(日) </p> <p class="lineup__place"> '
                '【埼玉】彩の国さいたま芸術劇場 大ホール<br />【東京】新宿文化センター 大ホール </p> </div> </a> </li>')
        rs = sc.parse_horipro(page, sc.TheaterIndex(CFG["schedule"]["theaters"]), TODAY)
        got = {(r.theater, r.start, r.end) for r in rs}
        self.assertIn(("彩の国さいたま芸術劇場 大ホール", dt.date(2026, 12, 17), dt.date(2026, 12, 21)), got)
        self.assertIn(("新宿文化センター 大ホール", dt.date(2027, 1, 29), dt.date(2027, 2, 7)), got)

    def test_shiki(self):
        data = json.loads((FX / "tickets" / "shiki_stage_list.json").read_text("utf-8"))
        runs = sc.shiki_runs(data, IDX)
        self.assertEqual([(r.theater, r.title) for r in runs if r.title == "ライオンキング"], [("有明四季劇場", "ライオンキング")])
        self.assertTrue(any(r.title == "エルコスの祈り" and r.theater == "自由劇場" for r in runs))

    def test_eplus_and_merge(self):
        perfs = tw.parse_eplus_list((FX / "tickets" / "eplus_list.html").read_text("utf-8"), require_venue=False, keep_lottery=True)
        ep = sc.eplus_runs([p for p in perfs if "ラ･カージュ" in p.title], "日生劇場")
        self.assertEqual(len(ep), 1)
        items = json.loads((FX / "schedule" / "toho_lineup.json").read_text("utf-8"))
        merged = sc.merge(ep + sc.parse_toho(items, IDX, TODAY))
        lac = [r for r in merged if r.theater == "日生劇場" and "カージュ" in r.title]
        self.assertEqual(len(lac), 1)                    # e+ と東宝を1本に統合
        self.assertEqual(lac[0].producer, "toho")
        self.assertEqual(lac[0].source, {"e+", "東宝"})
        self.assertEqual(lac[0].start, dt.date(2026, 12, 9))

    def test_takarazuka(self):
        a = sc.parse_takarazuka((FX / "schedule" / "takarazuka_revue.html").read_text("utf-8"), IDX, TODAY, "https://kageki.hankyu.co.jp")
        b = sc.parse_takarazuka((FX / "schedule" / "takarazuka_other.html").read_text("utf-8"), IDX, TODAY, "https://kageki.hankyu.co.jp")
        got = {(r.theater, r.start.isoformat()): r for r in a + b}
        art = got[("東京宝塚劇場", "2027-02-13")]
        self.assertIn("『天穹のアルテミス』", art.title)
        self.assertEqual(art.end, dt.date(2027, 3, 28))
        self.assertEqual(art.cast, ["鳳月杏", "天紫珠李"])
        self.assertEqual(art.producer, "takara")
        self.assertIn(("宝塚大劇場", "2026-12-12"), got)
        self.assertIn(("東京国際フォーラム ホールC", "2027-01-07"), got)
        self.assertIn(("東京建物ブリリアホール", "2027-02-09"), got)
        self.assertIn(("梅田芸術劇場 シアター・ドラマシティ", "2027-02-25"), got)
        self.assertIn(("日本青年館ホール", "2027-04-05"), got)
        self.assertFalse(any("エールの残照" in r.title for r in b))   # 全国ツアーは劇場なし

    def test_shochiku(self):
        rs = sc.parse_shochiku((FX / "schedule" / "shochiku_schedules.html").read_text("utf-8"), IDX, TODAY)
        got = [(r.theater, r.genre, r.start.isoformat(), r.end.isoformat()) for r in rs]
        self.assertIn(("新橋演舞場", "演劇・その他", "2026-11-14", "2026-12-25"), got)
        self.assertIn(("新橋演舞場", "歌舞伎", "2027-01-03", "2027-01-27"), got)
        self.assertIn(("新橋演舞場", "ミュージカル", "2027-02-03", "2027-02-26"), got)
        self.assertFalse(any(t == "歌舞伎座" for t, *_ in got))       # 対象外の劇場

    def test_yaesu(self):
        data = json.loads((FX / "schedule" / "yaesu_events.json").read_text("utf-8"))
        rs = sc.parse_yaesu(data, "東京建物 ぴあ シアター")
        got = {r.title: r for r in rs}
        self.assertEqual(got["詩と音楽の光景『エレクトラ』"].end, dt.date(2026, 12, 30))
        self.assertEqual(got["詩と音楽の光景『エレクトラ』"].url, "https://horipro-stage.jp/stage/electra2026/")
        self.assertNotIn("『僕のヒーローアカデミア』TVアニメ10周年記念展 OUR HERO", got)   # カンファレンス側
        self.assertEqual(len(rs), 3)

    def test_misonoza(self):
        rs = sc.parse_misonoza((FX / "schedule" / "misonoza_lineup.html").read_text("utf-8"), "御園座", TODAY)
        got = {r.title: r for r in rs}
        mary = got["ミュージカル 『メアリ・シェリー』"]
        self.assertEqual((mary.start, mary.end), (dt.date(2027, 5, 8), dt.date(2027, 5, 10)))
        self.assertEqual(mary.cast[:2], ["柚香光", "小池徹平"])
        self.assertEqual(len(mary.cast), 6)
        self.assertEqual(got["陽春特別歌舞伎"].end, dt.date(2027, 4, 25))
        self.assertEqual(got["ブロードウェイミュージカル『ファニーガール』"].cast[0], "望海風斗")
        tw_ = got["湖月わたる 宝塚歌劇退団 20th Anniversary TUMBLEWEED(タンブルウィード)"]
        self.assertEqual((tw_.start, tw_.end), (dt.date(2026, 11, 18), dt.date(2026, 11, 19)))
        self.assertEqual(tw_.cast, ["湖月わたる", "彩凪翔", "朴璐美", "真風涼帆"])

    def test_official_blocks(self):
        page = ('<section id="e001375" class="musical"><div class="txtArea"><h3><a href="/event/001375/"> ミュージカル『イザボー』 </a></h3>'
                '<dl class="date"><dt>［公演日］</dt> <dd>2027年 1月18日 (月) ～2027年 2月 1日 (月)</dd></dl></div></section>')
        spec = {"url": "https://toshima-theatre.jp/event/", "block": '<section id="e\\d+',
                "title": "<h3>([\\s\\S]*?)</h3>", "date": "［公演日］</dt>\\s*<dd>([\\s\\S]*?)</dd>", "link": '<h3><a href="([^"]+)"'}
        rs = sc.parse_official_blocks(page, spec, "東京建物ブリリアホール", TODAY)
        self.assertEqual(len(rs), 1)
        self.assertEqual((rs[0].title, rs[0].start, rs[0].end), ("ミュージカル『イザボー』", dt.date(2027, 1, 18), dt.date(2027, 2, 1)))
        self.assertEqual(rs[0].url, "https://toshima-theatre.jp/event/001375/")

    def test_config_specs_compile(self):
        import re, tomllib
        cfg = tomllib.loads((Path(sc.__file__).parent / "config.toml").read_text("utf-8"))
        for t in cfg["schedule"]["theaters"]:
            for k in ("block", "title", "date", "venue", "link"):
                if t.get("official_spec", {}).get(k):
                    re.compile(t["official_spec"][k])

    def test_eplus_detail(self):
        page = ('<a class="breadcrumb-list__trigger" href="/" itemprop="item"><span class="breadcrumb-list__name">TOP</span></a>'
                '<a class="breadcrumb-list__trigger" href="/sf/play" itemprop="item"><span class="breadcrumb-list__name">演劇･舞台･お笑い</span></a>'
                '<a class="breadcrumb-list__trigger" href="/sf/play/musical" itemprop="item"><span class="breadcrumb-list__name">ミュージカル</span></a>'
                '<a class="breadcrumb-list__trigger" href="/sf/detail/0231790008" itemprop="item"><span class="breadcrumb-list__name">作品</span></a>'
                '<dl><dt>出演</dt><dd>ジョルジュ:佐藤隆紀(LE VELVETS)<br>ザザことアルバン:石丸幹二<br><br>アンヌ:潤花 ほか<br><br>CREATIVES<br>演出 山田和也</dd>')
        d = sc.parse_eplus_detail(page)
        self.assertEqual(d["cast"], ["佐藤隆紀", "石丸幹二", "潤花"])
        self.assertEqual(sc.genre_from_eplus(d), "ミュージカル")
        self.assertEqual(sc.genre_from_eplus({"genre_path": "音楽", "hrefs": ["/sf/music"]}), "コンサート")

    def test_split_cast_spaces(self):
        self.assertEqual(sc.split_cast("出演 貫地谷しほり 増子倭文江 佐藤 大"), ["貫地谷しほり", "増子倭文江", "佐藤大"])

    def test_official_cast(self):
        page = ('<a id="cast"></a><h1><span>CAST</span></h1><dl><dt>ジョナサン</dt><dd><span class="name">松下優也</span>'
                '<span class="name">有澤樟太郎</span></dd></dl><a id="staff"></a><span class="name">演出家</span>')
        self.assertEqual(sc.parse_official_cast(page), (["松下優也", "有澤樟太郎"], None))
        self.assertEqual(sc.parse_official_cast('<h2>キャスト</h2><p>加藤和樹</p><p>城田優</p><p>ファントム役</p><h2>STAFF</h2><p>演出家</p>')[0],
                         ["加藤和樹", "城田優"])

    def test_classify(self):
        c = lambda t, keys=set(): sc.classify(t, keys, [tw.show_key(w) for w in CFG["filter"]["watchlist"]])
        self.assertEqual(c("ミュージカル『RRR』"), "ミュージカル")
        self.assertEqual(c("RRR", {"rrr"}), "ミュージカル")             # e+ ミュージカル一覧にあれば
        self.assertEqual(c("日生劇場 四月陽春歌舞伎"), "歌舞伎")
        self.assertEqual(c("STOMP ストンプ"), "演劇・その他")
        self.assertEqual(c("Naoto Kaiho Concert “ever after”"), "コンサート")
        self.assertEqual(c("レ・ミゼラブル"), "ミュージカル")             # 注目作品リスト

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
