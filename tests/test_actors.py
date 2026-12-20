import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import actors  # noqa: E402


class Actors(unittest.TestCase):
    def test_clean_name(self):
        self.assertEqual(actors.clean_name("白鳥藍良:新谷聖司"), "新谷聖司")
        self.assertEqual(actors.clean_name("【ゲスト】こっちのけんと"), "こっちのけんと")
        self.assertIsNone(actors.clean_name("【演出・再振付】熊川哲也"))
        self.assertIsNone(actors.clean_name("※五十音順"))
        self.assertEqual(actors.clean_name("尾上右近※12"), "尾上右近")

    def test_build_excludes_takara_shiki(self):
        run = lambda co, title, cast: {"t": "劇場", "title": title, "from": "2027-01-01", "to": "2027-01-31", "p": "day",
                                       "co": co, "url": "", "genre": "ミュージカル", "cast": cast}
        sched = {"generated": "2026-12-20T08:00", "start": "2026-12-01", "end": "2028-01-01", "runs": [
            run("toho", "作品A", ["山崎育三郎", "【出演】"]), run("takara", "宝塚", ["月城かなと"]),
            run("shiki", "四季", ["四季の人"]), run("other", "作品B", ["山崎育三郎"])]}
        d = actors.build(sched, dt.date(2026, 12, 20))
        names = {a["name"]: a for a in d["actors"]}
        self.assertEqual(set(names), {"山崎育三郎"})
        self.assertEqual(names["山崎育三郎"]["n1y"], 2)


if __name__ == "__main__":
    unittest.main()
