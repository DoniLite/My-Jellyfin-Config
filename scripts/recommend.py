#!/usr/bin/env python3
"""Recommandations automatiques : animes, films et séries proches de ce que tu regardes.

Chaque nuit :
  1. part des séries et films vus ou mis en favori dans Jellyfin ;
  2. demande à Seerr des titres proches ;
  3. ne fait une demande que si la réserve de recommandations non vues est sous
     RECOMMEND_MAX_HOURS et qu'il reste RECOMMEND_MIN_FREE_GB libres ;
  4. au plus RECOMMEND_PER_NIGHT titres, saison 1 seulement pour une série ;
  5. retire une recommandation jamais commencée après RECOMMEND_EXPIRE_DAYS jours.

Commandes:
  run [--apply]     dry-run par défaut ; --apply fait les demandes et les retraits
  status            réserve actuelle et recommandations suivies
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import sys
import urllib.parse

import media_cleanup as mc

STATE_DIR = os.path.join(mc.BASE_DIR, "state")
STATE_PATH = os.path.join(STATE_DIR, "recommend.json")
SUMMARY_PATH = os.path.join(STATE_DIR, "last-recommend.txt")
COLLECTION = "Recommandé pour toi"
TAKEN = {2, 3, 4, 5}  # Seerr: pending, processing, partially available, available
DEFAULT_MOVIE_MIN = 110
DEFAULT_EPISODE_MIN = 24
DEFAULT_EPISODES = 12


# --- Règles (pures, testées) -------------------------------------------------

def title_of(item: dict) -> str:
    return item.get("title") or item.get("name") or "?"


def pick(recs_by_seed: list[tuple[dict, list[dict]]], excluded: set, limit: int, seeds: list[dict] | None = None) -> list[dict]:
    """Classe les recommandations par poids des titres qui les proposent."""
    seed_keys = {(s["type"], s["tmdb"]) for s in (seeds or [s for s, _ in recs_by_seed])}
    scored: dict[tuple, dict] = {}
    for seed, recs in recs_by_seed:
        for item in recs:
            key = (item.get("mediaType"), item.get("id"))
            if key[0] not in ("tv", "movie") or not key[1]:
                continue
            if key in seed_keys or key in excluded:
                continue
            if (item.get("mediaInfo") or {}).get("status") in TAKEN:
                continue
            entry = scored.setdefault(key, {"type": key[0], "tmdb": key[1], "title": title_of(item),
                                            "vote": float(item.get("voteAverage") or 0), "score": 0.0, "because": []})
            entry["score"] += float(seed.get("weight", 1.0))
            if seed["title"] not in entry["because"]:
                entry["because"].append(seed["title"])
    ranked = sorted(scored.values(), key=lambda e: (e["score"] + e["vote"] / 100), reverse=True)
    chosen: list[dict] = []
    while ranked and len(chosen) < limit:
        types = {c["type"] for c in chosen}
        nxt = next((e for e in ranked if e["type"] not in types), ranked[0])
        chosen.append(nxt)
        ranked.remove(nxt)
    return chosen


def can_request(free_gb: float, reserve_hours: float, settings: dict) -> tuple[bool, str]:
    if free_gb < settings["min_free_gb"]:
        return False, f"espace libre {free_gb:.0f} Go < {settings['min_free_gb']} Go"
    if reserve_hours >= settings["max_hours"]:
        return False, f"réserve {reserve_hours:.1f} h >= {settings['max_hours']} h"
    return True, ""


def estimate_minutes(kind: str, details: dict, season: dict | None = None) -> int:
    if kind == "movie":
        return int(details.get("runtime") or DEFAULT_MOVIE_MIN)
    known = [e["runtime"] for e in (season or {}).get("episodes", []) if e.get("runtime")]
    if known:
        count = len((season or {}).get("episodes", []))
        return int(sum(known) + (count - len(known)) * (sum(known) / len(known)))
    runtimes = [x for x in (details.get("episodeRunTime") or []) if x]
    per_episode = runtimes[0] if runtimes else DEFAULT_EPISODE_MIN
    season1 = next((s for s in details.get("seasons") or [] if s.get("seasonNumber") == 1), None)
    episodes = (season1 or {}).get("episodeCount") or DEFAULT_EPISODES
    return int(per_episode * episodes)


def expired(tracked: list[dict], now: datetime.datetime, days: float, started) -> list[dict]:
    out = []
    for t in tracked:
        when = mc.parse_dt(t.get("date"))
        if when and (now - when).total_seconds() / 86400 >= days and not started(t):
            out.append(t)
    return out


# --- Accès aux services ------------------------------------------------------

def settings() -> dict:
    return {
        "max_hours": float(mc.cfg("RECOMMEND_MAX_HOURS", "15")),
        "min_free_gb": float(mc.cfg("RECOMMEND_MIN_FREE_GB", "50")),
        "per_night": int(mc.cfg("RECOMMEND_PER_NIGHT", "2")),
        "expire_days": float(mc.cfg("RECOMMEND_EXPIRE_DAYS", "30")),
        "seeds": int(mc.cfg("RECOMMEND_SEEDS", "8")),
    }


def seerr_key() -> str:
    key = mc.cfg("SEERR_API_KEY")
    if key:
        return key
    path = os.path.join(mc.BASE_DIR, "config", "seerr", "settings.json")
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)["main"]["apiKey"]


def seerr(path: str, method: str = "GET", data=None):
    base = mc.cfg("SEERR_URL", "http://localhost:5055").rstrip("/")
    return mc.http_json(base + "/api/v1" + path, method=method, headers={"X-Api-Key": seerr_key()}, data=data)


def tv_details(tmdb: int) -> dict:
    """Détails Seerr d'une série, complétés par la durée d'épisode que connaît Sonarr."""
    details = seerr(f"/tv/{tmdb}") or {}
    if not [x for x in details.get("episodeRunTime") or [] if x]:
        tvdb = (details.get("externalIds") or {}).get("tvdbId")
        if tvdb:
            try:
                found = mc.arr_get(mc.cfg("SONARR_URL"), mc.cfg("SONARR_API_KEY"), f"/api/v3/series/lookup?term=tvdb:{tvdb}") or []
                if found and found[0].get("runtime"):
                    details["episodeRunTime"] = [found[0]["runtime"]]
            except Exception:  # noqa: BLE001
                pass
    return details


def jf_library() -> dict[tuple, dict]:
    """Séries et films de Jellyfin indexés par (type, tmdb)."""
    user_id = mc.jf_user_id()
    params = {"Recursive": "true", "IncludeItemTypes": "Series,Movie", "Fields": "ProviderIds,UserData,RunTimeTicks",
              "Limit": "20000"}
    items = (mc.jf_get(f"/Users/{user_id}/Items?{urllib.parse.urlencode(params)}") or {}).get("Items", [])
    out = {}
    for item in items:
        tmdb = (item.get("ProviderIds") or {}).get("Tmdb")
        if tmdb and str(tmdb).isdigit():
            out[("tv" if item["Type"] == "Series" else "movie", int(tmdb))] = item
    return out


def jf_episodes(series_id: str) -> list[dict]:
    user_id = mc.jf_user_id()
    params = {"ParentId": series_id, "Recursive": "true", "IncludeItemTypes": "Episode", "IsMissing": "false",
              "Fields": "UserData,RunTimeTicks", "Limit": "5000"}
    return (mc.jf_get(f"/Users/{user_id}/Items?{urllib.parse.urlencode(params)}") or {}).get("Items", [])


def started_and_left(entry: dict, library: dict) -> tuple[bool, float]:
    """(commencé ?, minutes non vues) pour une recommandation suivie."""
    item = library.get((entry["type"], entry["tmdb"]))
    if not item:
        return False, float(entry.get("minutes") or 0)
    if entry["type"] == "movie":
        data = item.get("UserData") or {}
        started = bool(data.get("Played") or data.get("PlaybackPositionTicks"))
        left = 0.0 if data.get("Played") else (item.get("RunTimeTicks") or 0) / 6e8
        return started, left
    started, left = False, 0.0
    for ep in jf_episodes(item["Id"]):
        data = ep.get("UserData") or {}
        if data.get("Played") or data.get("PlaybackPositionTicks"):
            started = True
        if not data.get("Played"):
            left += (ep.get("RunTimeTicks") or 0) / 6e8
    return started, left


def seeds(library: dict, limit: int) -> list[dict]:
    """Titres vus récemment ou favoris ; un favori compte double."""
    user_id = mc.jf_user_id()
    params = {"Recursive": "true", "IncludeItemTypes": "Episode,Movie", "Filters": "IsPlayed", "SortBy": "DatePlayed",
              "SortOrder": "Descending", "Fields": "SeriesId", "Limit": "300"}
    played = (mc.jf_get(f"/Users/{user_id}/Items?{urllib.parse.urlencode(params)}") or {}).get("Items", [])
    by_id = {item["Id"]: (key, item) for key, item in library.items()}
    out: dict[tuple, dict] = {}
    for key, item in library.items():
        if (item.get("UserData") or {}).get("IsFavorite"):
            out[key] = {"type": key[0], "tmdb": key[1], "title": item["Name"], "weight": 2.0}
    for p in played:
        ref = by_id.get(p.get("SeriesId") or p["Id"])
        if ref and ref[0] not in out:
            out[ref[0]] = {"type": ref[0][0], "tmdb": ref[0][1], "title": ref[1]["Name"], "weight": 1.0}
        if len(out) >= limit:
            break
    return list(out.values())[:limit]


def load_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {"requested": [], "excluded": []}


def save_state(state: dict) -> None:
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_PATH)


def remove_media(entry: dict) -> None:
    """Retire une recommandation jamais commencée de Radarr/Sonarr (fichiers compris)."""
    if entry["type"] == "movie":
        base, key = mc.cfg("RADARR_URL"), mc.cfg("RADARR_API_KEY")
        for movie in mc.arr_get(base, key, f"/api/v3/movie?tmdbId={entry['tmdb']}") or []:
            mc.arr_request(base, key, f"/api/v3/movie/{movie['id']}?deleteFiles=true&addImportExclusion=true", "DELETE")
        return
    details = seerr(f"/tv/{entry['tmdb']}")
    tvdb = ((details or {}).get("externalIds") or {}).get("tvdbId")
    base, key = mc.cfg("SONARR_URL"), mc.cfg("SONARR_API_KEY")
    for series in mc.arr_get(base, key, "/api/v3/series") or []:
        if tvdb and series.get("tvdbId") == tvdb:
            mc.arr_request(base, key, f"/api/v3/series/{series['id']}?deleteFiles=true&addImportListExclusion=true", "DELETE")


def update_collection(library: dict, state: dict) -> None:
    ids = [library[(e["type"], e["tmdb"])]["Id"] for e in state["requested"] if (e["type"], e["tmdb"]) in library]
    user_id = mc.jf_user_id()
    params = {"Recursive": "true", "IncludeItemTypes": "BoxSet", "SearchTerm": COLLECTION}
    found = [b for b in (mc.jf_get(f"/Users/{user_id}/Items?{urllib.parse.urlencode(params)}") or {}).get("Items", [])
             if b.get("Name") == COLLECTION]
    if not found:
        if not ids:
            return
        mc.http_json(mc.jf_url("/Collections?" + urllib.parse.urlencode({"Name": COLLECTION, "Ids": ",".join(ids)})),
                     method="POST", headers=mc.JF_HEADERS)
        return
    box = found[0]["Id"]
    current = (mc.jf_get(f"/Users/{user_id}/Items?ParentId={box}") or {}).get("Items", [])
    current_ids = {i["Id"] for i in current}
    gone = current_ids - set(ids)
    new = set(ids) - current_ids
    if new:
        mc.http_json(mc.jf_url(f"/Collections/{box}/Items?Ids={','.join(new)}"), method="POST", headers=mc.JF_HEADERS)
    if gone:
        mc.http_json(mc.jf_url(f"/Collections/{box}/Items?Ids={','.join(gone)}"), method="DELETE", headers=mc.JF_HEADERS)


# --- Commandes ---------------------------------------------------------------

def reserve(state: dict, library: dict) -> tuple[float, dict]:
    hours, started = 0.0, {}
    for entry in state["requested"]:
        was_started, left = started_and_left(entry, library)
        started[(entry["type"], entry["tmdb"])] = was_started
        hours += left / 60
    return hours, started


def run(apply: bool) -> int:
    cfg = settings()
    state = load_state()
    library = jf_library()
    lines = [f"Recommandations du {datetime.date.today():%d/%m/%Y}"]
    hours, started = reserve(state, library)

    now = datetime.datetime.now(datetime.timezone.utc)
    for entry in expired(state["requested"], now, cfg["expire_days"], lambda t: started.get((t["type"], t["tmdb"]), False)):
        lines.append(f"  retiré (jamais commencé en {cfg['expire_days']:g} j) : {entry['title']}")
        if apply:
            try:
                remove_media(entry)
            except Exception as exc:  # noqa: BLE001
                lines.append(f"  ! retrait impossible de {entry['title']}: {exc}")
                continue
            state["requested"].remove(entry)
            state["excluded"].append([entry["type"], entry["tmdb"]])
    hours, started = reserve(state, library)

    free_gb = shutil.disk_usage(mc.media_root()).free / 1e9
    lines.append(f"  réserve non vue : {hours:.1f} h / {cfg['max_hours']:g} h ; espace libre : {free_gb:.0f} Go")
    ok, why = can_request(free_gb, hours, cfg)
    if not ok:
        lines.append(f"  aucune demande ce soir : {why}")
    else:
        seed_list = seeds(library, cfg["seeds"])
        recs_by_seed = []
        for seed in seed_list:
            try:
                payload = seerr(f"/{seed['type']}/{seed['tmdb']}/recommendations?page=1")
                recs_by_seed.append((seed, (payload or {}).get("results", [])))
            except Exception as exc:  # noqa: BLE001
                lines.append(f"  ! recommandations indisponibles pour {seed['title']}: {exc}")
        excluded = {tuple(x) for x in state["excluded"]} | {(e["type"], e["tmdb"]) for e in state["requested"]}
        excluded |= set(library.keys())
        budget = cfg["max_hours"] - hours
        for choice in pick(recs_by_seed, excluded, cfg["per_night"] * 3, seeds=seed_list):
            if len([l for l in lines if l.startswith("  demandé")]) >= cfg["per_night"]:
                break
            details = tv_details(choice["tmdb"]) if choice["type"] == "tv" else (seerr(f"/movie/{choice['tmdb']}") or {})
            minutes = estimate_minutes(choice["type"], details)
            if minutes / 60 > budget:
                continue
            because = ", ".join(choice["because"][:2])
            label = "film" if choice["type"] == "movie" else "série (saison 1)"
            lines.append(f"  demandé : {choice['title']} — {label}, ~{minutes / 60:.1f} h — parce que tu as aimé {because}")
            if apply:
                body = {"mediaType": choice["type"], "mediaId": choice["tmdb"]}
                if choice["type"] == "tv":
                    body["seasons"] = [1]
                seerr("/request", "POST", body)
                state["requested"].append({"type": choice["type"], "tmdb": choice["tmdb"], "title": choice["title"],
                                           "because": choice["because"], "minutes": minutes, "date": now.isoformat()})
            budget -= minutes / 60
        if not any(l.startswith("  demandé") for l in lines):
            lines.append("  rien de nouveau à proposer ce soir")

    if apply:
        save_state(state)
        try:
            update_collection(library, state)
        except Exception as exc:  # noqa: BLE001
            lines.append(f"  ! collection Jellyfin: {exc}")
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(SUMMARY_PATH, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    else:
        lines.append("  dry-run : rien n'est demandé ni retiré. Relancer avec --apply.")
    print("\n".join(lines))
    return 0


def status() -> int:
    state = load_state()
    library = jf_library()
    hours, started = reserve(state, library)
    print(f"Réserve non vue : {hours:.1f} h / {settings()['max_hours']:g} h")
    for entry in state["requested"]:
        flag = "commencé" if started.get((entry["type"], entry["tmdb"])) else "pas commencé"
        print(f"  {entry['date'][:10]}  {entry['title']}  ({flag}) — parce que tu as aimé {', '.join(entry['because'][:2])}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser("run")
    run_parser.add_argument("--apply", action="store_true")
    sub.add_parser("status")
    args = parser.parse_args()
    return run(args.apply) if args.command == "run" else status()


if __name__ == "__main__":
    sys.exit(main())
