#!/usr/bin/env python3
"""Nettoyage média pour Jellyfin + Sonarr/Radarr + qBittorrent.

Commandes:
  report                 état de l'espace, des médias vus et des torrents
  clean [--apply]        supprime les médias vus il y a plus de N jours
  torrents [--apply]     supprime les torrents assez seedés
  prune [--volumes]      nettoie le cache/build Docker
  auto                   clean + torrents + prune (pour le timer)

Par défaut, clean et torrents sont en dry-run. Ajouter --apply pour agir.
"""

from __future__ import annotations

import argparse
import datetime
import http.cookiejar
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_PATH = os.path.join(BASE_DIR, ".env")


def load_env(path: str) -> dict[str, str]:
    values: dict[str, str] = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            for raw in handle:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    return values


ENV = {**load_env(ENV_PATH), **os.environ}


def cfg(name: str, default: str = "") -> str:
    return ENV.get(name) or default


def human_size(value: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(value) < 1024:
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} PB"


def parse_dt(value: str | None) -> datetime.datetime | None:
    if not value:
        return None
    value = value.strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    if "." in value:
        head, rest = value.split(".", 1)
        frac = ""
        tail = ""
        for index, char in enumerate(rest):
            if char.isdigit():
                frac += char
            else:
                tail = rest[index:]
                break
        value = head + "." + frac[:6].ljust(6, "0") + tail
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def age_days(when: datetime.datetime) -> float:
    return (datetime.datetime.now(datetime.timezone.utc) - when).total_seconds() / 86400


def file_size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def file_mtime(path: str) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromtimestamp(os.path.getmtime(path), datetime.timezone.utc)
    except OSError:
        return None


def file_nlink(path: str) -> int:
    try:
        return os.stat(path).st_nlink
    except OSError:
        return 1


def media_root() -> str:
    return os.path.realpath(cfg("MEDIA_ROOT", "/home/doni/Videos"))


def host_path(path: str) -> str:
    """Convertit un chemin conteneur (/Videos/...) en chemin hôte."""
    if not path:
        return path
    prefix = cfg("JELLYFIN_PATH_PREFIX", "/Videos").rstrip("/")
    root = media_root()
    if path == prefix:
        return root
    if path.startswith(prefix + "/"):
        return os.path.join(root, path[len(prefix) + 1 :])
    return path


def under_media(path: str) -> bool:
    try:
        real = os.path.realpath(path)
    except OSError:
        return False
    root = media_root()
    return real == root or real.startswith(root + os.sep)


def http_json(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: dict | list | None = None,
    form: bool = False,
    timeout: int = 60,
):
    body = None
    request_headers = dict(headers or {})
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            if not raw:
                return None
            text = raw.decode(errors="replace")
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:400]
        raise RuntimeError(f"HTTP {exc.code} {method} {url}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Connexion impossible à {url}: {exc.reason}") from exc


# --- Jellyfin -----------------------------------------------------------------

JF_HEADERS = {"Authorization": f'MediaBrowser Token="{cfg("JELLYFIN_API_KEY")}"'}


def jf_url(path: str) -> str:
    return cfg("JELLYFIN_URL", "http://localhost:8096").rstrip("/") + path


def jf_get(path: str):
    return http_json(jf_url(path), headers=JF_HEADERS)


def jf_user_id() -> str:
    users = jf_get("/Users")
    wanted = cfg("JELLYFIN_USER", "Doni")
    for user in users or []:
        if user.get("Name") == wanted:
            return user["Id"]
    if users:
        return users[0]["Id"]
    raise RuntimeError("Aucun utilisateur Jellyfin trouvé")


def jf_watched() -> list[dict]:
    user_id = jf_user_id()
    params = {
        "Filters": "IsPlayed",
        "Recursive": "true",
        "IncludeItemTypes": "Movie,Episode",
        "Fields": "Path,ProviderIds,SeriesId,SeasonId,SeriesName,ParentIndexNumber,IndexNumber,UserData,DateCreated",
        "SortBy": "DatePlayed",
        "SortOrder": "Ascending",
        "Limit": "20000",
    }
    payload = jf_get(f"/Users/{user_id}/Items?{urllib.parse.urlencode(params)}")
    return (payload or {}).get("Items", [])


def jf_keep_context() -> dict:
    """Favoris (épisode, saison, série, film) et séries avec un épisode non vu présent."""
    user_id = jf_user_id()

    def ids(params: dict) -> list[dict]:
        base = {"Recursive": "true", "Fields": "SeriesId", "Limit": "20000"}
        base.update(params)
        payload = jf_get(f"/Users/{user_id}/Items?{urllib.parse.urlencode(base)}")
        return (payload or {}).get("Items", [])

    favorites = {i["Id"] for i in ids({"Filters": "IsFavorite", "IncludeItemTypes": "Series,Season,Episode,Movie"})}
    unplayed = ids({"Filters": "IsUnplayed", "IncludeItemTypes": "Episode", "IsMissing": "false"})
    in_progress = {i.get("SeriesId") for i in unplayed if i.get("SeriesId")}
    return {"favorites": favorites, "in_progress": in_progress}


def keep_reason(candidate: dict, ctx: dict) -> str | None:
    """Raison de garder un média vu, ou None s'il peut être supprimé."""
    item = candidate["item"]
    last = candidate.get("last")
    arrived = [d for d in (parse_dt(item.get("DateCreated")), candidate.get("mtime")) if d]
    if last and arrived and max(arrived) > last:
        return "nouveau fichier"
    if {item.get("Id"), item.get("SeasonId"), item.get("SeriesId")} & ctx["favorites"]:
        return "favori"
    if candidate.get("kind") != "movie" and item.get("SeriesId") and item.get("SeriesId") in ctx["in_progress"]:
        return "série en cours"
    return None


def jf_delete_item(item_id: str) -> None:
    http_json(jf_url(f"/Items/{item_id}"), method="DELETE", headers=JF_HEADERS)


def jf_refresh() -> None:
    http_json(jf_url("/Library/Refresh"), method="POST", headers=JF_HEADERS)


# --- Sonarr / Radarr ----------------------------------------------------------

def arr_get(base: str, key: str, path: str):
    return http_json(base.rstrip("/") + path, headers={"X-Api-Key": key})


def arr_request(base: str, key: str, path: str, method: str, data=None):
    return http_json(
        base.rstrip("/") + path,
        method=method,
        headers={"X-Api-Key": key},
        data=data,
    )


def radarr_index() -> dict[str, dict]:
    base = cfg("RADARR_URL", "http://localhost:7878")
    key = cfg("RADARR_API_KEY")
    if not key:
        return {}
    movies = arr_get(base, key, "/api/v3/movie") or []
    index: dict[str, dict] = {}
    for movie in movies:
        movie_file = movie.get("movieFile") or {}
        path = movie_file.get("path")
        if path:
            index[os.path.realpath(host_path(path))] = movie
    return index


def sonarr_index() -> dict[str, dict]:
    base = cfg("SONARR_URL", "http://localhost:8989")
    key = cfg("SONARR_API_KEY")
    if not key:
        return {}
    series_list = arr_get(base, key, "/api/v3/series") or []
    index: dict[str, dict] = {}
    for series in series_list:
        series_id = series.get("id")
        if not series_id:
            continue
        files = arr_get(base, key, f"/api/v3/episodefile?seriesId={series_id}") or []
        episodes = arr_get(base, key, f"/api/v3/episode?seriesId={series_id}") or []
        for episode_file in files:
            path = episode_file.get("path")
            if not path:
                continue
            linked = [ep for ep in episodes if ep.get("episodeFileId") == episode_file.get("id")]
            index[os.path.realpath(host_path(path))] = {
                "series": series,
                "file": episode_file,
                "episodes": linked,
            }
    return index


def delete_radarr(movie: dict) -> None:
    base = cfg("RADARR_URL", "http://localhost:7878")
    key = cfg("RADARR_API_KEY")
    movie = dict(movie)
    movie["monitored"] = False
    try:
        arr_request(base, key, f"/api/v3/movie/{movie['id']}", "PUT", movie)
    except RuntimeError:
        arr_request(
            base,
            key,
            "/api/v3/movie/editor",
            "PUT",
            {"movieIds": [movie["id"]], "monitored": False},
        )
    movie_file = movie.get("movieFile") or {}
    if movie_file.get("id"):
        arr_request(base, key, f"/api/v3/moviefile/{movie_file['id']}", "DELETE")


def delete_sonarr(entry: dict) -> None:
    base = cfg("SONARR_URL", "http://localhost:8989")
    key = cfg("SONARR_API_KEY")
    episode_ids = [ep["id"] for ep in entry.get("episodes", []) if ep.get("id")]
    if episode_ids:
        arr_request(
            base,
            key,
            "/api/v3/episode/monitor",
            "PUT",
            {"episodeIds": episode_ids, "monitored": False},
        )
    arr_request(base, key, f"/api/v3/episodefile/{entry['file']['id']}", "DELETE")


# --- qBittorrent --------------------------------------------------------------

class Qbit:
    def __init__(self) -> None:
        self.base = cfg("QBIT_URL", "http://localhost:8080").rstrip("/")
        self.username = cfg("QBIT_USER", "admin")
        self.password = cfg("QBIT_PASS")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def request(self, path: str, method: str = "GET", data: dict | None = None) -> str:
        url = self.base + path
        headers = {"Referer": self.base, "Origin": self.base}
        body = None
        if data is not None:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as response:
                return response.read().decode(errors="replace")
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"qBittorrent HTTP {exc.code} {path}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"qBittorrent injoignable: {exc.reason}") from exc

    def login(self) -> None:
        body = self.request(
            "/api/v2/auth/login",
            "POST",
            {"username": self.username, "password": self.password},
        )
        if body.strip() == "Fails.":
            raise RuntimeError("qBittorrent: identifiants refusés")

    def torrents(self) -> list[dict]:
        body = self.request("/api/v2/torrents/info")
        return json.loads(body) if body else []

    def delete(self, hashes: list[str], delete_files: bool = True) -> None:
        if not hashes:
            return
        self.request(
            "/api/v2/torrents/delete",
            "POST",
            {
                "hashes": "|".join(hashes),
                "deleteFiles": "true" if delete_files else "false",
            },
        )


def arr_queue_hashes() -> set[str]:
    """Hash des téléchargements que Sonarr/Radarr n'ont pas encore importés."""
    hashes: set[str] = set()
    for base_name, key_name in (("SONARR_URL", "SONARR_API_KEY"), ("RADARR_URL", "RADARR_API_KEY")):
        key = cfg(key_name)
        if not key:
            continue
        queue = arr_get(cfg(base_name), key, "/api/v3/queue?pageSize=1000") or {}
        for record in queue.get("records", []):
            if record.get("downloadId"):
                hashes.add(record["downloadId"].upper())
    return hashes


def torrent_pending(torrent: dict, pending: set[str]) -> bool:
    return (torrent.get("hash") or "").upper() in pending


def torrents_for_path(path: str, torrents: list[dict]) -> list[dict]:
    """Retrouve les torrents hardlinkés au fichier via son inode."""
    downloads = os.path.join(media_root(), "downloads", "complete")
    if not os.path.isdir(downloads):
        return []
    try:
        result = subprocess.run(
            ["find", downloads, "-samefile", path],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    matches: list[dict] = []
    for found in result.stdout.splitlines():
        for torrent in torrents:
            content_path = host_path(torrent.get("content_path") or "")
            if not content_path:
                save_path = host_path(torrent.get("save_path") or "")
                name = torrent.get("name") or ""
                content_path = os.path.join(save_path, name)
            if found == content_path or found.startswith(content_path.rstrip("/") + os.sep):
                if torrent not in matches:
                    matches.append(torrent)
                break
    return matches


# --- Commandes ---------------------------------------------------------------

def build_indexes():
    try:
        radarr = radarr_index()
    except Exception as exc:  # noqa: BLE001
        print(f"  ! Radarr indisponible: {exc}")
        radarr = {}
    try:
        sonarr = sonarr_index()
    except Exception as exc:  # noqa: BLE001
        print(f"  ! Sonarr indisponible: {exc}")
        sonarr = {}
    return radarr, sonarr


def watched_candidates(include_unmanaged: bool, radarr: dict, sonarr: dict) -> list[dict]:
    items = jf_watched()
    candidates: list[dict] = []
    for item in items:
        user_data = item.get("UserData") or {}
        if not user_data.get("Played"):
            continue
        last_played = parse_dt(user_data.get("LastPlayedDate"))
        if not last_played:
            continue
        path = host_path(item.get("Path"))
        if not path or not under_media(path) or not os.path.isfile(path):
            continue
        real = os.path.realpath(path)
        kind = "unmanaged"
        managed = None
        if real in radarr:
            kind = "movie"
            managed = radarr[real]
        elif real in sonarr:
            kind = "episode"
            managed = sonarr[real]
        elif not include_unmanaged:
            continue
        candidates.append(
            {
                "item": item,
                "path": path,
                "real": real,
                "size": file_size(path),
                "nlink": file_nlink(path),
                "age": age_days(last_played),
                "mtime": file_mtime(path),
                "last": last_played,
                "kind": kind,
                "managed": managed,
            }
        )
    return candidates


def print_candidates(candidates: list[dict]) -> None:
    if not candidates:
        print("  Aucun média éligible.")
        return
    print(f"  {'ÂGE':>7}  {'TAILLE':>10}  {'LIENS':>5}  {'TYPE':<9}  CHEMIN")
    for candidate in sorted(candidates, key=lambda c: c["size"], reverse=True):
        age = f"{candidate['age']:.1f}j"
        kind = candidate["kind"]
        print(
            f"  {age:>7}  {human_size(candidate['size']):>10}  "
            f"{candidate['nlink']:>5}  {kind:<9}  {candidate['path']}"
        )
    total = sum(c["size"] for c in candidates)
    immediate = sum(c["size"] for c in candidates if c["nlink"] == 1)
    print(
        f"\n  Total: {human_size(total)} — libérable immédiatement: {human_size(immediate)} "
        f"(le reste est hardlinké avec les torrents)"
    )


def run_clean(days: float, apply: bool, include_unmanaged: bool, with_torrents: bool) -> None:
    print(f"\n=== Médias vus depuis plus de {days:g} jours ===")
    try:
        radarr, sonarr = build_indexes()
        candidates = watched_candidates(include_unmanaged, radarr, sonarr)
    except Exception as exc:  # noqa: BLE001
        print(f"  ! Impossible de lire Jellyfin: {exc}")
        return
    candidates = [c for c in candidates if c["age"] >= days]
    try:
        keep_ctx = jf_keep_context()
    except Exception as exc:  # noqa: BLE001
        print(f"  ! Impossible de lire favoris/séries en cours, rien n'est supprimé: {exc}")
        return
    kept = []
    for candidate in candidates:
        candidate["keep"] = keep_reason(candidate, keep_ctx)
        if candidate["keep"]:
            kept.append(candidate)
    candidates = [c for c in candidates if not c["keep"]]
    for candidate in kept:
        print(f"  gardé ({candidate['keep']}): {candidate['path']}")
    print_candidates(candidates)

    if not apply:
        print("\n  Mode dry-run : aucune suppression. Relancer avec --apply.")
        return
    if not candidates:
        return

    qbit = None
    torrents: list[dict] = []
    if with_torrents:
        try:
            qbit = Qbit()
            qbit.login()
            torrents = qbit.torrents()
        except Exception as exc:  # noqa: BLE001
            print(f"  ! qBittorrent indisponible: {exc}")
            qbit = None

    deleted = 0
    freed_now = 0
    freed_later = 0
    removed_torrents = 0
    for candidate in candidates:
        path = candidate["path"]
        matches = torrents_for_path(path, torrents) if (qbit and with_torrents) else []
        try:
            if candidate["kind"] == "movie":
                delete_radarr(candidate["managed"])
            elif candidate["kind"] == "episode":
                delete_sonarr(candidate["managed"])
            else:
                jf_delete_item(candidate["item"]["Id"])
            deleted += 1
            if candidate["nlink"] == 1:
                freed_now += candidate["size"]
            else:
                freed_later += candidate["size"]
            if qbit and matches:
                qbit.delete([t["hash"] for t in matches], delete_files=True)
                removed_torrents += len(matches)
            print(f"  supprimé: {path}")
        except Exception as exc:  # noqa: BLE001
            print(f"  ! échec {path}: {exc}")

    if deleted:
        try:
            jf_refresh()
        except Exception as exc:  # noqa: BLE001
            print(f"  ! refresh Jellyfin: {exc}")
    print(
        f"\n  {deleted} média(s) supprimé(s) — {human_size(freed_now)} libérés maintenant, "
        f"{human_size(freed_later)} après nettoyage des torrents."
    )
    if removed_torrents:
        print(f"  {removed_torrents} torrent(s) supprimé(s) avec leurs fichiers.")


def run_torrents(min_ratio: float, min_days: float, apply: bool) -> None:
    print(f"\n=== Torrents seedés (ratio >= {min_ratio:g} ou {min_days:g} jours) ===")
    try:
        qbit = Qbit()
        qbit.login()
        torrents = qbit.torrents()
    except Exception as exc:  # noqa: BLE001
        print(f"  ! qBittorrent indisponible: {exc}")
        return
    try:
        pending = arr_queue_hashes()
    except Exception as exc:  # noqa: BLE001
        print(f"  ! Files Sonarr/Radarr illisibles, aucun torrent supprimé: {exc}")
        return
    eligible: list[dict] = []
    for torrent in torrents:
        if float(torrent.get("progress") or 0) < 0.999:
            continue
        if torrent_pending(torrent, pending):
            print(f"  gardé (pas encore importé): {torrent.get('name')}")
            continue
        ratio = float(torrent.get("ratio") or 0)
        seed_days = max(0, int(torrent.get("seeding_time") or 0)) / 86400
        if ratio >= min_ratio or seed_days >= min_days:
            eligible.append(torrent)

    if not eligible:
        print("  Aucun torrent éligible.")
        return
    total = 0
    print(f"  {'RATIO':>6}  {'JOURS':>6}  {'TAILLE':>10}  NOM")
    for torrent in sorted(eligible, key=lambda t: int(t.get("size") or 0), reverse=True):
        size = int(torrent.get("size") or 0)
        total += size
        ratio = float(torrent.get("ratio") or 0)
        seed_days = max(0, int(torrent.get("seeding_time") or 0)) / 86400
        print(f"  {ratio:>6.2f}  {seed_days:>6.1f}  {human_size(size):>10}  {torrent.get('name')}")
    print(f"\n  Total: {human_size(total)}")

    if not apply:
        print("\n  Mode dry-run : aucune suppression. Relancer avec --apply.")
        return
    qbit.delete([t["hash"] for t in eligible], delete_files=True)
    print(f"\n  {len(eligible)} torrent(s) supprimé(s) avec leurs fichiers.")


def run_prune(volumes: bool) -> None:
    print("\n=== Nettoyage Docker ===")
    env = {**os.environ, "PATH": "/usr/local/bin:/usr/bin:/bin:" + os.environ.get("PATH", "")}
    commands = [
        ["docker", "builder", "prune", "-f"],
        ["docker", "image", "prune", "-f"],
    ]
    if volumes:
        commands.append(["docker", "volume", "prune", "-f"])
    for command in commands:
        print(f"  $ {' '.join(command)}")
        subprocess.run(command, check=False, env=env)
    print("\n  État final :")
    subprocess.run(["docker", "system", "df"], check=False, env=env)


def cmd_report(args: argparse.Namespace) -> None:
    root = media_root()
    usage = shutil.disk_usage(root)
    print("=== Espace disque ===")
    print(
        f"  {root}: {human_size(usage.used)} utilisés / {human_size(usage.total)} "
        f"({human_size(usage.free)} libres)"
    )
    print("\n=== Dossiers ===")
    for name in ("downloads/complete", "downloads/incomplete", "tv", "movies", "complete"):
        path = os.path.join(root, name)
        if os.path.isdir(path):
            try:
                result = subprocess.run(
                    ["du", "-sb", path], capture_output=True, text=True, timeout=120, check=False
                )
                size = int(result.stdout.split()[0]) if result.stdout else 0
            except (OSError, subprocess.TimeoutExpired, ValueError):
                size = 0
            print(f"  {name:<22} {human_size(size):>10}")

    print(f"\n=== Médias vus ===")
    try:
        radarr, sonarr = build_indexes()
        candidates = watched_candidates(True, radarr, sonarr)
        print_candidates(candidates[: args.limit])
        if len(candidates) > args.limit:
            print(f"  ... {len(candidates) - args.limit} autre(s) (--limit pour en voir plus)")
    except Exception as exc:  # noqa: BLE001
        print(f"  ! Impossible de lire Jellyfin: {exc}")

    print("\n=== Torrents ===")
    try:
        qbit = Qbit()
        qbit.login()
        torrents = qbit.torrents()
    except Exception as exc:  # noqa: BLE001
        print(f"  ! qBittorrent indisponible: {exc}")
        return
    total = sum(int(t.get("size") or 0) for t in torrents)
    seeding = [t for t in torrents if float(t.get("progress") or 0) >= 0.999]
    eligible = [
        t
        for t in seeding
        if float(t.get("ratio") or 0) >= float(cfg("QBIT_MIN_RATIO", "2"))
        or max(0, int(t.get("seeding_time") or 0)) / 86400 >= float(cfg("QBIT_MIN_DAYS", "7"))
    ]
    print(f"  {len(torrents)} torrent(s), {human_size(total)}")
    print(f"  {len(seeding)} terminé(s), {len(eligible)} éligible(s) au nettoyage")


def cmd_clean(args: argparse.Namespace) -> None:
    run_clean(args.days, args.apply, args.include_unmanaged, args.with_torrents)


def cmd_torrents(args: argparse.Namespace) -> None:
    run_torrents(args.min_ratio, args.min_days, args.apply)


def cmd_prune(args: argparse.Namespace) -> None:
    run_prune(args.volumes)


def cmd_auto(args: argparse.Namespace) -> None:
    days = args.days
    include_unmanaged = cfg("CLEANUP_INCLUDE_UNMANAGED", "0") == "1"
    run_clean(days, True, include_unmanaged, False)
    run_torrents(
        float(cfg("QBIT_MIN_RATIO", "2")),
        float(cfg("QBIT_MIN_DAYS", "7")),
        True,
    )
    if datetime.date.today().weekday() == 6 or args.prune_now:
        run_prune(False)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    report = sub.add_parser("report", help="état de l'espace et des médias vus")
    report.add_argument("--limit", type=int, default=50, help="nombre de médias affichés")
    report.set_defaults(func=cmd_report)

    clean = sub.add_parser("clean", help="supprime les médias vus")
    clean.add_argument("--days", type=float, default=float(cfg("CLEANUP_DAYS", "7")))
    clean.add_argument("--apply", action="store_true", help="supprimer réellement")
    clean.add_argument(
        "--include-unmanaged",
        action="store_true",
        help="inclure les médias absents de Sonarr/Radarr (ancienne bibliothèque)",
    )
    clean.add_argument(
        "--with-torrents",
        action="store_true",
        help="supprimer aussi les torrents hardlinkés aux fichiers supprimés",
    )
    clean.set_defaults(func=cmd_clean)

    torrents = sub.add_parser("torrents", help="supprime les torrents assez seedés")
    torrents.add_argument("--min-ratio", type=float, default=float(cfg("QBIT_MIN_RATIO", "2")))
    torrents.add_argument("--min-days", type=float, default=float(cfg("QBIT_MIN_DAYS", "7")))
    torrents.add_argument("--apply", action="store_true", help="supprimer réellement")
    torrents.set_defaults(func=cmd_torrents)

    prune = sub.add_parser("prune", help="nettoie le cache/build Docker")
    prune.add_argument("--volumes", action="store_true", help="inclure les volumes inutilisés")
    prune.set_defaults(func=cmd_prune)

    auto = sub.add_parser("auto", help="clean + torrents + prune (timer)")
    auto.add_argument("--days", type=float, default=float(cfg("CLEANUP_DAYS", "7")))
    auto.add_argument("--prune-now", action="store_true", help="forcer le prune Docker")
    auto.set_defaults(func=cmd_auto)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not cfg("JELLYFIN_API_KEY"):
        print("JELLYFIN_API_KEY manquant dans .env", file=sys.stderr)
        return 1
    try:
        args.func(args)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"Erreur: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
