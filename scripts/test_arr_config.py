import re
import unittest

import arr_config as a

TITLES = {
    "[ToonsHub] Spare Me Great Lord S03E14 1080p IVI WEB-DL AAC2.0 H.264 (Dawang Raoming, Multi-Subs)": None,
    "[ToonsHub] Black Clover S02E11 1080p BILI WEB-DL AAC2.0 H.265 (Multi-Subs)": None,
    "Black Clover S02E13 1080p BILI WEB-DL AAC2.0 H.264-VARYG (Black Clover 2nd Season, Multi-Sub)": None,
    "[Gecko] Spare Me, Great Lord! - S03E15 (Da Wang Rao Ming 3) [1080p]": None,
    "Saving.general.Yang.2013.MULTi.AC3.DVDRIP-Psykoten": "VF",
    "Arcane.S02E01.MULTi.1080p.WEB.x265-GRP": "VF",
    "Dead.Mount.Death.Play.S01E13.VOSTFR.1080p.WEB.x264": "VOSTFR",
    "Show.S01E01.FRENCH.720p.HDTV": "VF",
    "Show.S01E01.SUBFRENCH.720p.WEB": "VOSTFR",
    "Show S01E01 VF 1080p": "VF",
    "Show S01E01 MULTi VOSTFR 1080p": "VOSTFR",
}


def language(title: str) -> str | None:
    def match(name):
        specs = a.WANTED_FORMATS[name]["specs"]
        return all(bool(re.search(s["fields"][0]["value"], title)) != s["negate"] for s in specs if s["required"])
    return "VF" if match("VF") else "VOSTFR" if match("VOSTFR") else None


class Formats(unittest.TestCase):
    def test_titles(self):
        for title, expected in TITLES.items():
            with self.subTest(title=title):
                self.assertEqual(language(title), expected)

    def test_scores_rank_vf_then_vostfr_and_reject_no_french(self):
        vf, vost, x265 = (a.WANTED_FORMATS[n]["score"] for n in ("VF", "VOSTFR", "x265"))
        self.assertGreater(vf, vost + x265)
        self.assertGreaterEqual(vost, a.MIN_SCORE)
        self.assertLess(x265, a.MIN_SCORE)


if __name__ == "__main__":
    unittest.main()
