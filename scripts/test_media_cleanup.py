import datetime as dt
import unittest

import media_cleanup as m

NOW = dt.datetime(2026, 12, 28, tzinfo=dt.timezone.utc)


def cand(kind="episode", played="2026-12-10T20:00:00Z", created="2026-12-01T10:00:00Z", series="S1", season="SE1", item="I1", mtime=None):
    item_data = {"Id": item, "SeriesId": series, "SeasonId": season, "DateCreated": created,
                 "UserData": {"Played": True, "LastPlayedDate": played}}
    return {"item": item_data, "kind": kind, "last": m.parse_dt(played), "mtime": mtime}


def ctx(favorites=(), in_progress=()):
    return {"favorites": set(favorites), "in_progress": set(in_progress)}


class KeepReason(unittest.TestCase):
    def test_watched_long_ago_and_finished_series_is_deleted(self):
        self.assertIsNone(m.keep_reason(cand(), ctx()))

    def test_file_added_after_last_play_is_kept(self):
        # VF downloaded on 27/12 replacing a VOSTFR watched on 20/12
        c = cand(played="2026-12-20T19:00:00Z", created="2026-12-27T13:19:00Z")
        self.assertEqual(m.keep_reason(c, ctx()), "nouveau fichier")

    def test_file_mtime_after_last_play_is_kept(self):
        c = cand(played="2026-12-20T19:00:00Z", mtime=m.parse_dt("2026-12-27T13:19:00Z"))
        self.assertEqual(m.keep_reason(c, ctx()), "nouveau fichier")

    def test_favorite_episode_season_or_series_is_kept(self):
        for fav in ("I1", "SE1", "S1"):
            self.assertEqual(m.keep_reason(cand(), ctx(favorites=[fav])), "favori")

    def test_series_in_progress_is_kept(self):
        self.assertEqual(m.keep_reason(cand(), ctx(in_progress=["S1"])), "série en cours")

    def test_movie_ignores_series_rules(self):
        c = cand(kind="movie", series=None, season=None)
        self.assertIsNone(m.keep_reason(c, ctx(in_progress=[None])))

    def test_torrent_still_in_arr_queue_is_kept(self):
        self.assertTrue(m.torrent_pending({"hash": "abc"}, {"ABC"}))
        self.assertFalse(m.torrent_pending({"hash": "abc"}, {"DEF"}))


if __name__ == "__main__":
    unittest.main()
