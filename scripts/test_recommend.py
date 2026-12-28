import datetime as dt
import unittest

import recommend as r

NOW = dt.datetime(2026, 12, 28, tzinfo=dt.timezone.utc)


def rec(kind, tmdb, title, vote=7.0, status=None):
    item = {"mediaType": kind, "id": tmdb, "voteAverage": vote}
    item["title" if kind == "movie" else "name"] = title
    if status:
        item["mediaInfo"] = {"status": status}
    return item


SEED_A = {"type": "tv", "tmdb": 1, "title": "Dead Mount Death Play", "weight": 2.0}
SEED_B = {"type": "movie", "tmdb": 2, "title": "Saving General Yang", "weight": 1.0}


class Pick(unittest.TestCase):
    def test_orders_by_weighted_votes_and_keeps_the_reason(self):
        picks = r.pick([(SEED_A, [rec("tv", 10, "Vinland Saga"), rec("tv", 11, "Mob Psycho")]),
                        (SEED_B, [rec("tv", 11, "Mob Psycho")])], excluded=set(), limit=1)
        self.assertEqual([p["tmdb"] for p in picks], [11])
        self.assertEqual(picks[0]["because"], ["Dead Mount Death Play", "Saving General Yang"])

    def test_skips_owned_requested_seeds_and_excluded(self):
        recs = [rec("tv", 1, "Dead Mount Death Play"),            # a seed itself
                rec("tv", 12, "Already there", status=5),         # available in the library
                rec("tv", 13, "Requested", status=2),             # pending in Seerr
                rec("tv", 14, "Expired before"),                  # excluded by state
                rec("tv", 15, "Fresh")]
        picks = r.pick([(SEED_A, recs)], excluded={("tv", 14)}, limit=5, seeds=[SEED_A])
        self.assertEqual([p["tmdb"] for p in picks], [15])

    def test_status_unknown_or_deleted_is_allowed(self):
        picks = r.pick([(SEED_A, [rec("tv", 16, "Gone", status=1), rec("tv", 17, "Deleted", status=6)])],
                       excluded=set(), limit=5)
        self.assertEqual(sorted(p["tmdb"] for p in picks), [16, 17])

    def test_mixes_media_types_when_possible(self):
        recs = [rec("tv", 20, "Show A", 9), rec("tv", 21, "Show B", 8.9), rec("movie", 22, "Film C", 6)]
        picks = r.pick([(SEED_A, recs)], excluded=set(), limit=2)
        self.assertEqual({p["type"] for p in picks}, {"tv", "movie"})


class Budget(unittest.TestCase):
    SETTINGS = {"max_hours": 15, "min_free_gb": 50, "per_night": 2}

    def test_allows_under_both_limits(self):
        self.assertEqual(r.can_request(120, 4.0, self.SETTINGS), (True, ""))

    def test_refuses_when_reserve_reached(self):
        ok, why = r.can_request(120, 15.0, self.SETTINGS)
        self.assertFalse(ok)
        self.assertIn("15", why)

    def test_refuses_when_disk_low(self):
        ok, why = r.can_request(40, 0.0, self.SETTINGS)
        self.assertFalse(ok)
        self.assertIn("50", why)


class Estimate(unittest.TestCase):
    def test_movie_runtime(self):
        self.assertEqual(r.estimate_minutes("movie", {"runtime": 102}), 102)

    def test_tv_first_season_only(self):
        details = {"episodeRunTime": [24], "seasons": [{"seasonNumber": 0, "episodeCount": 3},
                                                      {"seasonNumber": 1, "episodeCount": 12},
                                                      {"seasonNumber": 2, "episodeCount": 12}]}
        self.assertEqual(r.estimate_minutes("tv", details), 24 * 12)

    def test_tv_uses_real_episode_runtimes_when_known(self):
        season = {"episodes": [{"runtime": 55}, {"runtime": 58}, {"runtime": None}]}
        self.assertEqual(r.estimate_minutes("tv", {"episodeRunTime": []}, season), 55 + 58 + 56)

    def test_missing_data_uses_defaults(self):
        self.assertEqual(r.estimate_minutes("movie", {}), 110)
        self.assertEqual(r.estimate_minutes("tv", {}), 24 * 12)


class Expire(unittest.TestCase):
    def test_only_old_and_never_started(self):
        tracked = [
            {"type": "tv", "tmdb": 30, "date": "2026-11-20T00:00:00+00:00"},  # old, not started
            {"type": "tv", "tmdb": 31, "date": "2026-11-20T00:00:00+00:00"},  # old, started
            {"type": "movie", "tmdb": 32, "date": "2026-12-20T00:00:00+00:00"},  # recent
        ]
        started = {("tv", 31)}
        out = r.expired(tracked, NOW, 30, lambda t: (t["type"], t["tmdb"]) in started)
        self.assertEqual([t["tmdb"] for t in out], [30])


if __name__ == "__main__":
    unittest.main()
