#!/usr/bin/env python3
"""Applique la configuration voulue à Sonarr et Radarr. Relançable sans risque.

- formats personnalisés `VF` (+1000), `VOSTFR` (+500) et `x265` (+100) ;
- profil `Léger (x265)` : 720p/1080p, mises à niveau jusqu'à la VF (score 1000),
  VOSTFR acceptée en repli (+500), rien sans français ; Radarr accepte aussi DVD/SD en repli.

Commandes:
  apply [--dry-run]
"""

from __future__ import annotations

import argparse
import sys

import media_cleanup as mc

PROFILE = "Léger (x265)"
# MULTi = plusieurs pistes audio, dont le français ; « Multi-Subs » = sous-titres seulement, souvent sans français
VF_REGEX = r"(?i)\b(vff|vfq|vfi|vf2|vf|truefrench|french|multi(?![ ._-]?subs?\b))\b"
VOST_REGEX = r"(?i)\b(vostfr|vost|subfrench)\b"
X265_REGEX = r"(?i)\b(x265|hevc|h\.?265)\b"
HD = {"HDTV-720p", "WEBRip-720p", "WEBDL-720p", "Bluray-720p", "HDTV-1080p", "WEBRip-1080p", "WEBDL-1080p", "Bluray-1080p"}
SD_FALLBACK = {"SDTV", "DVD", "WEBDL-480p", "WEBRip-480p", "Bluray-480p", "Bluray-576p"}


def title_spec(name: str, regex: str, negate: bool = False, required: bool = True) -> dict:
    return {"name": name, "implementation": "ReleaseTitleSpecification", "negate": negate, "required": required,
            "fields": [{"name": "value", "value": regex}]}


MIN_SCORE = 500  # une sortie sans VF ni VOSTFR est refusée

WANTED_FORMATS = {
    "VF": {"score": 1000, "specs": [title_spec("VF ou MULTi dans le titre", VF_REGEX),
                                     title_spec("Pas VOSTFR", VOST_REGEX, negate=True)],
           "aliases": ["VFF/MULTi"]},
    "VOSTFR": {"score": 500, "specs": [title_spec("VOSTFR dans le titre", VOST_REGEX)], "aliases": []},
    "x265": {"score": 100, "specs": [title_spec("x265", X265_REGEX, required=False)], "aliases": []},
}


def walk(items):
    for item in items:
        yield item
        yield from walk(item.get("items") or [])


def quality_name(item: dict) -> str | None:
    return (item.get("quality") or {}).get("name")


def ensure_formats(base: str, key: str, dry: bool, log: list[str]) -> dict[str, int]:
    existing = mc.arr_get(base, key, "/api/v3/customformat") or []
    ids = {}
    for name, want in WANTED_FORMATS.items():
        found = next((c for c in existing if c["name"] in [name] + want["aliases"]), None)
        body = {"name": name, "includeCustomFormatWhenRenaming": False, "specifications": want["specs"]}
        if found:
            same = found["name"] == name and [
                (s["name"], s["negate"], s["required"], s["fields"][0]["value"]) for s in found["specifications"]
            ] == [(s["name"], s["negate"], s["required"], s["fields"][0]["value"]) for s in want["specs"]]
            ids[name] = found["id"]
            if not same:
                log.append(f"  format {name}: mis à jour")
                if not dry:
                    mc.arr_request(base, key, f"/api/v3/customformat/{found['id']}", "PUT", dict(body, id=found["id"]))
        else:
            log.append(f"  format {name}: créé")
            if not dry:
                ids[name] = mc.arr_request(base, key, "/api/v3/customformat", "POST", body)["id"]
    return ids


def ensure_profile(app: str, base: str, key: str, format_ids: dict[str, int], dry: bool, log: list[str]) -> None:
    profiles = mc.arr_get(base, key, "/api/v3/qualityprofile") or []
    profile = next((p for p in profiles if p["name"] == PROFILE), None)
    if not profile:
        template = next(p for p in profiles if p["name"] in ("HD - 720p/1080p", "HD-1080p", "Any"))
        profile = {k: v for k, v in template.items() if k != "id"}
        profile["name"] = PROFILE
        log.append(f"  profil {PROFILE}: créé depuis {template['name']}")
    allowed = HD | (SD_FALLBACK if app == "radarr" else set())
    for item in walk(profile["items"]):
        name = quality_name(item)
        if name:
            item["allowed"] = name in allowed
        elif item.get("items"):
            item["allowed"] = any(quality_name(i) in allowed for i in item["items"])
    profile.update({"upgradeAllowed": True, "minFormatScore": MIN_SCORE, "cutoffFormatScore": 1000, "minUpgradeFormatScore": 1})
    scores = {format_ids.get(n): w["score"] for n, w in WANTED_FORMATS.items() if format_ids.get(n)}
    known = {f["format"] for f in profile.get("formatItems", [])}
    for fid in scores:
        if fid not in known:
            profile.setdefault("formatItems", []).append({"format": fid, "score": 0})
    for f in profile["formatItems"]:
        if f["format"] in scores:
            f["score"] = scores[f["format"]]
    log.append(f"  profil {PROFILE}: mises à niveau jusqu'à la VF, qualités {'HD + DVD/SD en repli' if app == 'radarr' else 'HD'}")
    if dry:
        return
    if "id" in profile:
        mc.arr_request(base, key, f"/api/v3/qualityprofile/{profile['id']}", "PUT", profile)
    else:
        mc.arr_request(base, key, "/api/v3/qualityprofile", "POST", profile)


def apply(dry: bool) -> int:
    log: list[str] = []
    for app in ("sonarr", "radarr"):
        base, key = mc.cfg(f"{app.upper()}_URL"), mc.cfg(f"{app.upper()}_API_KEY")
        if not key:
            log.append(f"{app}: clé API absente du .env, étape sautée")
            continue
        log.append(app)
        ids = ensure_formats(base, key, dry, log)
        ensure_profile(app, base, key, ids, dry, log)
    if dry:
        log.append("dry-run : rien n'a été modifié.")
    print("\n".join(log))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    a = sub.add_parser("apply")
    a.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    return apply(args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
