# Home TV stack

Stack automatisée : `Prowlarr → Sonarr/Radarr → qBittorrent → Jellyfin`, avec
**Seerr** pour les demandes façon Netflix, **Bazarr** pour les sous-titres, et un
**nettoyage automatique** de l'espace disque.

## Services

| Service | Rôle | URL locale | Port |
|---|---|---|---|
| Jellyfin | lecture | http://localhost:8096 | 8096 |
| qBittorrent | moteur de téléchargement | http://localhost:8080 | 8080 |
| Sonarr | séries | http://localhost:8989 | 8989 |
| Radarr | films | http://localhost:7878 | 7878 |
| Prowlarr | indexeurs (C411) | http://localhost:9696 | 9696 |
| Seerr | demandes façon Netflix | http://localhost:5055 | 5055 |
| Bazarr | sous-titres | http://localhost:6767 | 6767 |
| Joal | ratio (projet séparé `../Joal`) | — | — |

## État actuel

- **qBittorrent** : identifiants `admin` / `QBIT_PASS` du `.env`,
  chemins `downloads/complete` + `incomplete`, port `6881`, catégories `tv` et
  `movies`.
- **Sonarr / Radarr** : racines `/Videos/tv` et `/Videos/movies`, hardlinks +
  renommage activés, client qBittorrent branché avec `removeCompleted` désactivé
  (les torrents restent en seed pour le ratio).
- **Profil léger** : `Léger (x265)` (id `7`) dans Sonarr et Radarr, avec les
  custom formats `x265` (+100) et `VFF/MULTi` (+50). Plafonds de taille :
  720p max 12 / préféré 8 Mo/min, 1080p max 25 / préféré 16 Mo/min, Remux refusé.
- **Prowlarr** : indexeur `C411` actif, Sonarr + Radarr liés en `Full Sync`.
- **Seerr 3.5.2** : connecté à Jellyfin, Sonarr et Radarr ; bibliothèques
  `Séries` et `Films` activées ; onboarding terminé. Remplace Jellyseerr (dont
  l'ancien client Jellyfin n'était plus compatible avec Jellyfin 12).
- **Jellyfin 12.4.0** : bibliothèques `Séries → /Videos/tv` et
  `Films → /Videos/movies`. Les anciennes bibliothèques par série ont été
  supprimées après migration des médias existants vers `/Videos/tv`.
- **Bazarr** : Sonarr/Radarr activés, profil de langue `Français` créé et
  providers publics activés (`embeddedsubtitles`, `gestdown`, `subf2m`,
  `yifysubtitles`, `tvsubtitles`). Les sous-titres seront cherchés
  automatiquement dès qu'il y aura du contenu dans Sonarr/Radarr.
- **Nettoyage** : script `scripts/media_cleanup.py` + timer systemd
  `media-cleanup.timer` actifs (tous les jours à 04:30).
- **Docker** : cache de build nettoyé (~17 Go récupérés). Environ **147 Go
  libres** sur `/`.
- **Transmission** : ancien conteneur supprimé.

## Arborescence

`/home/doni/Videos` est monté en **`/Videos`** dans tous les conteneurs (même
chemin qu'avant, pour que les bibliothèques Jellyfin existantes continuent de
fonctionner).

```
/home/doni/Videos          -> /Videos dans les conteneurs
├── downloads/
│   ├── complete/          qBittorrent écrit ici
│   └── incomplete/
├── tv/                    Sonarr range ici
├── movies/                Radarr range ici
├── complete/              ancien dossier (séries déjà téléchargées)
├── Camera/                inchangé
└── Screencasts/           inchangé
```

`downloads/` et `tv|movies/` sont sur le **même disque** : Sonarr/Radarr crée des
**hardlinks** au lieu de copier. Le fichier est visible par Jellyfin sans prendre
deux fois la place, et le torrent continue de seeder pour le ratio.

> Ne jamais supprimer un torrent juste après le téléchargement : laisse
> Sonarr/Radarr importer par hardlink, puis laisse le seed tourner. Le nettoyage
> automatique s'occupe des torrents assez seedés.

## Premier lancement

```bash
cd ~/Documents/Servers/Jellyfin
docker compose up -d
```

Tout est déjà configuré. Les sections ci-dessous servent de référence si tu dois
reconstruire un service.

## Configuration, dans cet ordre

### 1. qBittorrent (http://localhost:8080)

Identifiants : `admin` / la valeur de `QBIT_PASS` dans `.env`. Si tu changes le mot de passe dans
**Options → WebUI**, reporte-le dans Sonarr et Radarr et dans `QBIT_PASS` du `.env`
(Settings → Download Clients → qBittorrent).

- Téléchargements → dossier par défaut : `/Videos/downloads/complete`
- Téléchargements → dossier temporaire : `/Videos/downloads/incomplete`
- Connexion → port d'écoute : `6881`
- Catégories : `tv` et `movies`

### 2. Prowlarr (http://localhost:9696)

1. **Indexers → Add Indexer** : `C411` (déjà actif).
2. **Settings → Apps → Add Application** : Sonarr puis Radarr.
   - Prowlarr URL : `http://prowlarr:9696`
   - Sonarr : `http://sonarr:8989`, Radarr : `http://radarr:7878`
   - Colle la clé API de chaque app (Settings → General → API Key)
   - **Sync Level: Full Sync**

### 3. Sonarr (http://localhost:8989) et Radarr (http://localhost:7878)

Pour chacun :

- **Settings → Media Management** : hardlinks + renommage activés.
- **Settings → Download Clients → qBittorrent** :
  - Host `qbittorrent`, port `8080`, identifiants du WebUI.
  - Catégorie `tv` (Sonarr) / `movies` (Radarr).
- **Settings → Root Folders** : `/Videos/tv` (Sonarr) / `/Videos/movies` (Radarr).
- **Settings → Profiles** : `Léger (x265)` (id `7`).

Ensuite tu ajoutes une série/film, tu choisis `Léger (x265)`, et c'est parti. Le
profil privilégie x265, MULTi/VFF et les fichiers légers.

### 4. Seerr (http://localhost:5055)

Seerr remplace Jellyseerr. L'onboarding est déjà fait :

- Serveur Jellyfin : hôte `jellyfin`, port `8096`, SSL désactivé, URL base vide.
- Sonarr : `sonarr:8989`, racine `/Videos/tv`, profil `Léger (x265)`.
- Radarr : `radarr:7878`, racine `/Videos/movies`, profil `Léger (x265)`.
- Bibliothèques activées : `Séries` et `Films` uniquement.

Si tu réinstalles Seerr : ne mets **pas** `http://` dans le champ « hostname »
(sinon erreur `INVALID_URL`), utilise `jellyfin`, `sonarr`, `radarr`.

### 5. Bazarr (http://localhost:6767)

Bazarr est configuré :

- Sonarr et Radarr activés, synchronisation automatique.
- Profil de langue `Français` (`fr`) créé et défini par défaut pour les séries
  et les films.
- Providers activés : `embeddedsubtitles`, `gestdown`, `subf2m`,
  `yifysubtitles`, `tvsubtitles`.

Si tu veux plus de sources, ajoute OpenSubtitles.com dans
**Settings → Providers** (compte gratuit + clé API).

## Nettoyage automatique

Le script `scripts/media_cleanup.py` gère l'espace disque. Il est en **dry-run
par défaut** : rien n'est supprimé sans `--apply`.

### Commandes

```bash
cd ~/Documents/Servers/Jellyfin

# Voir l'espace, les médias vus et les torrents
python3 scripts/media_cleanup.py report

# Simulation : médias vus il y a plus de 7 jours
python3 scripts/media_cleanup.py clean --days 7

# Suppression réelle (contenus gérés par Sonarr/Radarr)
python3 scripts/media_cleanup.py clean --days 7 --apply

# Inclure aussi l'ancienne bibliothèque /Videos/complete (non gérée)
python3 scripts/media_cleanup.py clean --days 7 --apply --include-unmanaged

# Supprimer aussi les torrents hardlinkés aux fichiers supprimés
python3 scripts/media_cleanup.py clean --days 7 --apply --with-torrents

# Torrents assez seedés (ratio >= 2 OU 7 jours de seed)
python3 scripts/media_cleanup.py torrents --min-ratio 2 --min-days 7 --apply

# Cache Docker (build + images dangling)
python3 scripts/media_cleanup.py prune

# Tout : clean + torrents + prune du dimanche
python3 scripts/media_cleanup.py auto
```

### Ce que fait `auto`

Le timer `media-cleanup.timer` lance `auto` chaque jour à **04:30
(Africa/Algiers)** :

1. **Médias vus** : supprime les fichiers regardés depuis plus de
   `CLEANUP_DAYS` jours (7 par défaut).
   - Film géré par Radarr : démonitorage + suppression du fichier.
   - Épisode géré par Sonarr : démonitorage de l'épisode + suppression du fichier.
   - Ancienne bibliothèque : ignorée par défaut (`CLEANUP_INCLUDE_UNMANAGED=0`).
2. **Torrents** : supprime les torrents terminés dont le ratio est >= 2 **ou**
   qui seedent depuis >= 7 jours, avec leurs fichiers.
3. **Docker** : le dimanche, nettoie le cache de build et les images dangling.

Le timer tourne même session fermée (`Linger=yes`).

### Réglages `.env`

```dotenv
CLEANUP_DAYS=7
CLEANUP_INCLUDE_UNMANAGED=0   # 1 = inclure l'ancienne bibliothèque
QBIT_MIN_RATIO=2
QBIT_MIN_DAYS=7
```

Les URLs et clés API (Jellyfin, Sonarr, Radarr, qBittorrent) sont aussi dans
`.env`, qui est ignoré par Git.

### Surveiller le timer

```bash
systemctl --user status media-cleanup.timer
systemctl --user start media-cleanup.service   # lancer maintenant
journalctl --user -u media-cleanup.service -n 50
```

### Hardlinks et espace réel

Quand un fichier est hardlinké entre `downloads/` et `tv|movies/`, supprimer le
lien de la bibliothèque ne libère **rien** tant que le torrent garde l'autre
lien. C'est le nettoyage des torrents (`torrents` ou `--with-torrents`) qui
libère réellement l'espace. `report` affiche le nombre de liens (`LIENS`) pour
chaque fichier.

## Migration des séries existantes (faite)

Les 6 séries qui étaient dans `/home/doni/Videos/complete/` ont été ajoutées à
Sonarr (racine `/Videos/tv`) et importées :

- **Black Clover** (S02E05 uniquement)
- **Fool Night** (S01 complète, 12 épisodes)
- **Keijo!!!!!!!!** (S01 complète, 12 épisodes)
- **The Apothecary Diaries** (S03E05 uniquement)
- **Firefly Wedding / Les Noces des lucioles** (S01E01 uniquement)
- **The Misfit of Demon King Academy** (S01+S02 complètes, 37 épisodes)

Les fichiers sont dans `/Videos/tv/<Série>/Season N/`, Sonarr les a reconnus, et
les anciennes bibliothèques Jellyfin par série ont été supprimées. Il ne reste
que `Séries` et `Films` dans Jellyfin.

Le dossier legacy `/home/doni/Videos/complete` est vide. Si tu veux compléter
les séries partielles (Black Clover, Apothecary Diaries, Firefly Wedding),
lance une recherche dans Sonarr ou demande-les via Seerr.

## Notes

- **Espace disque** : ~147 Go libres. Une saison 1080p ≈ 15–30 Go. Le disque USB
  de 149 Go est encore en diagnostic (table `AHDI`, une seule partition de
  ~513 Mo visible, pas de système de fichiers valide).
- **Joal** reste dans son projet séparé (`../Joal`). Il n'interfère pas avec
  qBittorrent.
- **TV webOS** : le client Jellyfin est dans le store LG. Sur une marque webOS
  non-LG, un boîtier Android TV sera plus confortable qu'un sideload.
- **VPN** : pour router qBittorrent via un VPN, on ajoutera un conteneur gluetun
  et qBittorrent passera en `network_mode: service:gluetun`.
- **Volumes Docker** : 143 volumes inutilisés (~6 Go) ne sont pas supprimés
  automatiquement. Vérifie-les avant un `docker volume prune` ou
  `media_cleanup.py prune --volumes`.

## Dépannage

- **Jellyfin 12** : les appels API doivent utiliser
  `Authorization: MediaBrowser Token="..."`. L'ancien header
  `X-Emby-Authorization` renvoie `400`.
- **Seerr** : `INVALID_URL` si le hostname contient `http://`. Utilise un nom
  d'hôte nu (`jellyfin`, `sonarr`, `radarr`).
- **qBittorrent** : le login API exige les en-têtes `Referer` et `Origin`
  (`http://localhost:8080`).
- **Clés API** : Sonarr/Radarr/Prowlarr dans `config/*/config.xml`, Jellyfin via
  **Tableau de bord → Clés API** (une clé `media-cleanup` existe déjà).
