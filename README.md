# CRIT

Bot Discord (discord.py) dédié aux critiques d'œuvres : un carnet de notes type Senscritique / Letterboxd, commun à tous les serveurs, avec fiches en Components V2 (`LayoutView`) et persistance SQLite.

---

## Fonctionnalités

Noter (0 à 10, entier ; une étoile = 2 points) films et séries (TMDB), jeux (Steam), albums et morceaux (Spotify) ou livres (Open Library), avec commentaire optionnel (spoiler possible). Fiches d'œuvre, journal, signets, listes communes, affinités de goût, profil + XP, top du serveur, et annonces des nouvelles notes. Les récompenses de profil se craftent dans `cogs/reviews/progress.py`.

Notes, XP, signets, favoris et préférences suivent le membre sur tous les serveurs où est CRIT. Les vues « serveur » (catalogue, top, moyennes, critiques d'une fiche, recommandations, annonces) ne comptent que les membres présents sur ce serveur ; réglages, listes communes et streams planifiés restent propres au serveur.

Un message qui n'est qu'un lien TMDB, IMDb, Letterboxd, Steam, Spotify ou Open Library reçoit la fiche de l'œuvre en réponse, si au moins un membre du serveur l'a déjà notée. Sinon, ou dans une phrase, clic droit sur le message → **Ouvrir la fiche**.

## Commandes

- `/search` — catalogues externes : fiche, noter, signet ou liste (autocomplete dès 2 lettres)
- `/stream` — lives en cours (fiches liées) ; lie le tien ou planifie un stream
- `/carnet` — page d'un membre : profil, journal, signets et affinités (aussi via clic droit → Voir le carnet). En décembre et janvier, un onglet de plus ouvre le **CRIT Wrapped** : la rétrospective de l'année, du membre et du serveur, à partager dans le salon
- `/explore` — feuillette ce que le serveur a déjà noté : récentes, catalogue, top et pour toi
- `/listes` — listes communes : titre, description, droits d'édition (autocomplete pour ouvrir une liste)
- `/reglages` — tes préférences (recherche, date, annonces, listes, stream) et l'apparence de tes étoiles, communes à tous les serveurs
- `/config` — panneau de configuration réservé à la modération (salons d'annonces par type, commentaires)
- `/help` — aide : commandes et comment noter
- `/appairer` — connecter une application (Iocast…) à ton carnet avec le code qu'elle affiche
- `/applications` — les applications connectées à ton carnet, et **Retirer** pour couper l'accès

Chaque commande ouvre un seul message privé : choisir une œuvre y affiche sa fiche, la flèche **←** en haut ramène au menu précédent, et **Au hasard** tire une œuvre dans les signets, une liste ou le catalogue. Sur une fiche publiée dans le salon, utilisable par tous, chaque bouton agit pour la personne qui clique, sans réafficher la fiche : **Noter** ouvre son formulaire, le signet bascule dans ses signets, la liste propose ses listes, **Critiques** lui montre les avis du serveur.

## Administration

Commandes propriétaire (préfixe `&`) : `ping`, `restart`, `update` (git pull + redémarrage du bot et de l'API), `shutdown`, gestion des cogs (`cogs`, `load`, `unload`, `reload`) et synchronisation des slash commands (`sync`).

Sur raspserver, deux services utilisateur (`deploy/`) : `crit-bot` et `crit-api`. Installation ou réinstallation : `deploy/installer.sh` (venv `.venv`, données rangées dans `data/`, services activés). Journaux : `journalctl --user -u crit-bot` / `-u crit-api`.

## API

`https://crit.eigenwe.lt/api/v1/…` (Cloudflare Tunnel → `127.0.0.1:8810`) ; le reste de `crit.eigenwe.lt` est gardé pour un futur site, sur la même adresse que l'API. Documentation interactive : `/api/docs`. L’API expose le profil, les notes, les signets, le catalogue et les listes. Un membre peut aussi noter une œuvre avec un jeton qui l’y autorise.

Chaque requête porte `Authorization: Bearer crit_…`. Une clé de service voit tout ; un jeton de membre voit ses données, celles des membres avec qui il partage un serveur, et les serveurs où il est présent.

**Obtenir un jeton (appairage)**, comme une télé connectée :

1. l'application appelle `POST /api/v1/appairage` avec `{"client": "Iocast · PC salon"}` (et `"membre": "<id Discord>"` pour que la demande arrive aussi en message privé) ; elle reçoit `code` (à afficher, ex. `K7F-2QX`) et `code_appareil` (secret, à garder) ;
2. le membre approuve sur Discord : `/appairer K7F-2QX`, ou **Autoriser** dans le message privé (demain : sur le site) ;
3. l'application appelle `POST /api/v1/appairage/jeton` avec `{"code_appareil": …}` toutes les 3 s : `en_attente`, puis `accepte` avec le jeton, remis une seule fois (403 refusée, 410 expirée au bout de 10 min).

L’application peut préciser les permissions qu’elle demande dans `POST /api/v1/appairage`, par exemple `["profile:read", "catalogue:read", "reviews:read", "servers:read", "reviews:write"]`. Discord affiche ces permissions avant la confirmation. Si le champ est omis, le jeton reçoit les droits de lecture historiques. Les jetons existants conservent leurs droits et ne gagnent pas le droit d’écrire des notes.

**Ajouter une œuvre.** `POST /api/v1/oeuvres/tmdb` avec `{"type": "movie", "id": "603"}` renvoie l’œuvre du carnet, ajoutée depuis TMDB si personne ne l’a encore notée. Il faut un jeton doté de `reviews:write` et `TMDB_API_KEY` dans `.env`.

**Noter une œuvre.** Envoyer `PUT /api/v1/moi/notes/{media_id}` avec `{"note": 8}` et un jeton membre doté de `reviews:write`. La note est un entier de 0 à 10 et `media_id` désigne une œuvre déjà référencée dans CRIT. L’auteur est celui du jeton. L’API renvoie 204 et conserve le commentaire, la date de visionnage et le réglage de spoiler. Répéter la même note ne crée aucun doublon. Les écritures concurrentes sur la même note suivent l’ordre de validation. Ajouter `"annoncer": true` pour que le bot annonce la note sur les serveurs du membre, selon ses réglages d’annonce, comme une note donnée sur Discord. L’annonce porte en bas « **depuis** » suivi du nom de l’application. Elle n’est faite que si la note change, et elle est abandonnée si le bot ne la reprend pas dans l’heure.

Les nouveaux jetons d’application peuvent consulter et révoquer leur propre accès. Les autres accès se gèrent depuis Discord. Chaque application a son jeton ; `/applications` (ou `GET`/`DELETE /api/v1/moi/jetons`) les liste et les retire. Un compte garde ses 10 jetons les plus récents.

**Comptes** : un compte CRIT est un identifiant (`user_id`). Venu de Discord, c'est l'identifiant Discord ; la table `identities` relie chaque moyen de connexion (Discord aujourd'hui, d'autres demain) à son compte. Un compte créé sans Discord aura un petit identifiant (< 10¹⁵), qui ne peut pas croiser un identifiant Discord.

Sur le serveur, pour dépanner : `.venv/bin/python -m api jeton creer --membre <id> NOM`, `jeton lister`, `jeton revoquer <n°>`, et `jeton creer --service NOM` pour une clé de service.

## Code

- `core/` — le carnet sans Discord, partagé par le bot et l'API : `schema.py` (schéma versionné et migrations), `db.py` (connexion), `carnet.py` (toutes les requêtes), `acces.py` (comptes, jetons, appairage), `progression.py` (courbe d'XP, titres)
- `api/` — l'API web (FastAPI) : `app.py` (routes), `modeles.py` (réponses), `auth.py` (contrôle d'accès)
- `cogs/acces/` — `/appairer`, `/applications` et le message privé des demandes d'accès
- `tests/` — schéma et migrations, API, appairage, parcours du bot sur une vraie base (`python -m pytest`, dépendances dans `requirements-dev.txt`)

`cogs/reviews/` :

- `reviews.py` — le cog : commandes, écouteurs, annonces
- `storage.py` / `live.py` — données du carnet côté Discord (via `core`) et suivi des lives (mixins du cog)
- `providers.py` — catalogues externes ; `links.py` — reconnaissance des liens
- `wrapped.py` — calculs du CRIT Wrapped (une note importée ne compte que si l'œuvre a été vue dans l'année)
- `constants.py`, `formatting.py`, `prefs.py`, `progress.py`, `streaming.py` — briques du bot
- `ui/` — les menus : `base` (socle, onglets, Retour), `fiche` (rendu et messages publics), `session` (fiche privée unique), `actions` (ses boutons), `navigation` (clics sur les messages publics), `streams`, `profile`, `wrapped`, `preferences`, `lists`, `server`, `settings` (config et aide)

## Données

Tout vit dans `data/` (hors git) : `carnet.db` (le carnet), `fiches.db` (fiches publiées, propre au bot), `sauvegardes/` (copie avant chaque migration), `archives/`.

`carnet.db` a un schéma versionné (`PRAGMA user_version`, migrations dans `core/schema.py`, chacune en une seule transaction) : tables STRICT, clés étrangères actives (supprimer une liste emporte ses œuvres), contraintes sur les valeurs fermées (note entière de 0 à 10, types d'œuvre, dates `AAAA-MM-JJ`). Le bot et l'API ouvrent la même base (WAL) ; le premier qui démarre la migre.

## Stack

- [discord.py](https://discordpy.readthedocs.io/) — interface Discord (Components V2 / `LayoutView`)
- [FastAPI](https://fastapi.tiangolo.com/) + uvicorn — l'API web
- aiosqlite — persistance locale (SQLite)
- aiohttp — clients TMDB, Steam, Spotify, Open Library
- python-dotenv — configuration via `.env` (`TOKEN`, `APP_ID`, `TMDB_API_KEY`, `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` ; facultatifs : `CRIT_BASE`, `CRIT_API_HOTE`, `CRIT_API_PORT`)

## Licence

[MIT](LICENSE) — Acrone, 2026
