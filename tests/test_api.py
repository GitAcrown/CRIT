"""API : jetons, droits d'accès et contenu des réponses."""

from __future__ import annotations

import asyncio
import sqlite3

import pytest
from fastapi.testclient import TestClient

from core import Database
from core.schema import VERSION, preparer

G1, G2 = 111, 222
ALICE, BOB, CAROL = 1001, 1002, 1003  # Alice et Bob sur G1 ; Carol seule sur G2


@pytest.fixture()
def client(tmp_path, monkeypatch):
    chemin = tmp_path / "carnet.db"
    monkeypatch.setenv("CRIT_BASE", str(chemin))
    preparer(chemin)
    conn = sqlite3.connect(chemin)
    conn.executemany(
        """INSERT INTO media (id, source, source_id, media_type, title, subtitle, year, genres, extra_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (1, "tmdb", "603", "movie", "Matrix", "Wachowski", 1999, "Action|Science-Fiction", '{"runtime": 136}'),
            (2, "tmdb", "1399", "tv", "Game of Thrones", "", 2011, "", "{}"),
            (3, "steam", "620", "game", "Portal 2", "Valve", 2011, "", "{}"),
        ],
    )
    conn.executemany(
        """INSERT INTO reviews (user_id, media_id, rating, comment, experienced_at, spoiler, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (ALICE, 1, 9, "Culte.", "2026-09-03", 0, 10, 10),
            (BOB, 1, 6, "Ça a vieilli.", "", 1, 20, 20),
            (ALICE, 2, 7, "", "ongoing", 0, 30, 30),
            (CAROL, 3, 10, "", "", 0, 40, 40),
        ],
    )
    conn.executemany(
        "INSERT INTO members (guild_id, user_id) VALUES (?, ?)", [(G1, ALICE), (G1, BOB), (G2, CAROL)]
    )
    conn.executemany(
        "INSERT INTO users (user_id, name, avatar_url, updated_at) VALUES (?, ?, ?, 0)",
        [(ALICE, "Alice", "https://cdn/a.png"), (BOB, "Bob", None)],
    )
    conn.execute("INSERT INTO watchlist (user_id, media_id, added_at) VALUES (?, 3, 50)", (BOB,))
    conn.execute("INSERT INTO favorites (user_id, slot, media_id) VALUES (?, 1, 1)", (ALICE,))
    conn.execute("INSERT INTO profiles (user_id, xp) VALUES (?, 1402)", (ALICE,))
    conn.execute(
        """INSERT INTO shared_lists (id, guild_id, owner_id, title, edit_mode, allowed_types, created_at)
           VALUES (1, ?, ?, 'À voir', 'public', 'movie,tv', 5)""",
        (G1, ALICE),
    )
    conn.execute("INSERT INTO shared_list_items (list_id, media_id, added_by, added_at) VALUES (1, 2, ?, 6)", (BOB,))
    conn.commit()
    conn.close()

    from api.app import app
    from core.acces import creer_jeton

    async def jetons() -> dict[str, str]:
        db = await Database.ouvrir(chemin)
        try:
            return {
                "service": (await creer_jeton(db, user_id=None, label="bot"))[1],
                "alice": (await creer_jeton(db, user_id=ALICE, label="Iocast"))[1],
                "carol": (await creer_jeton(db, user_id=CAROL, label="Iocast"))[1],
            }
        finally:
            await db.close()

    tokens = asyncio.run(jetons())
    with TestClient(app) as c:
        c.jetons = tokens  # type: ignore[attr-defined]
        yield c


def _h(client, qui: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {client.jetons[qui]}"}


def test_sante_sans_jeton(client):
    r = client.get("/api/v1/sante")
    assert r.status_code == 200 and r.json() == {"ok": True, "schema_base": VERSION}


def test_jeton_obligatoire(client):
    assert client.get("/api/v1/moi").status_code == 401
    assert client.get("/api/v1/moi", headers={"Authorization": "Bearer crit_faux"}).status_code == 401
    assert client.get("/api/v1/moi", headers={"Authorization": "Bearer autre"}).status_code == 401


def test_moi(client):
    assert client.get("/api/v1/moi", headers=_h(client, "service")).json() == {
        "type": "service", "membre": None, "serveurs": [], "identites": [], "noms_serveurs": {},
        "permissions": ["profile:read", "catalogue:read", "reviews:read", "signets:read", "servers:read", "lists:read"],
    }
    moi = client.get("/api/v1/moi", headers=_h(client, "alice")).json()
    assert moi["membre"].pop("profil")
    assert moi["membre"] == {"id": str(ALICE), "nom": "Alice", "avatar": "https://cdn/a.png"}
    assert moi["serveurs"] == [str(G1)]


def test_droits_des_membres(client):
    alice = _h(client, "alice")
    assert client.get(f"/api/v1/membres/{BOB}/notes", headers=alice).status_code == 200  # même serveur
    assert client.get(f"/api/v1/membres/{CAROL}/notes", headers=alice).status_code == 403
    assert client.get(f"/api/v1/serveurs/{G2}/catalogue", headers=alice).status_code == 403
    assert client.get(f"/api/v1/serveurs/{G1}/catalogue", headers=alice).status_code == 200
    service = _h(client, "service")
    assert client.get(f"/api/v1/membres/{CAROL}/notes", headers=service).status_code == 200
    assert client.get(f"/api/v1/serveurs/{G2}/catalogue", headers=service).status_code == 200


def test_revocation(client):
    alice = _h(client, "alice")
    assert client.get("/api/v1/moi", headers=alice).status_code == 200
    conn = sqlite3.connect(client.app.state.db.chemin)
    conn.execute("UPDATE api_tokens SET revoked_at=1 WHERE user_id=?", (ALICE,))
    conn.commit()
    conn.close()
    assert client.get("/api/v1/moi", headers=alice).status_code == 401


def test_journal_et_note(client):
    alice = _h(client, "alice")
    page = client.get(f"/api/v1/membres/{ALICE}/notes", headers=alice).json()
    assert page["total"] == 2
    assert [e["oeuvre"]["titre"] for e in page["elements"]] == ["Game of Thrones", "Matrix"]
    serie, film = page["elements"]
    assert serie["en_cours"] is True and serie["vu_le"] is None
    assert film["vu_le"] == "2026-09-03" and film["note"] == 9
    assert film["oeuvre"]["genres"] == ["Action", "Science-Fiction"]
    assert film["oeuvre"]["details"] == {"runtime": 136}

    films = client.get(f"/api/v1/membres/{ALICE}/notes?type=movie&limite=1", headers=alice).json()
    assert films["total"] == 1 and len(films["elements"]) == 1
    assert client.get(f"/api/v1/membres/{ALICE}/notes?type=podcast", headers=alice).status_code == 422

    note = client.get(f"/api/v1/membres/{BOB}/notes/1", headers=alice).json()
    assert note["note"] == 6 and note["spoiler"] is True and note["oeuvre"]["id"] == 1
    assert client.get(f"/api/v1/membres/{BOB}/notes/2", headers=alice).status_code == 404


def test_profil_et_signets(client):
    alice = _h(client, "alice")
    profil = client.get(f"/api/v1/membres/{ALICE}", headers=alice).json()
    assert profil["xp"] == 1402 and profil["niveau"] == 5 and profil["titre"] == "Critique"
    assert profil["notes"] == 2 and profil["commentaires"] == 1
    assert [o["titre"] for o in profil["favoris"]] == ["Matrix"]
    signets = client.get(f"/api/v1/membres/{BOB}/signets", headers=alice).json()
    assert signets == [{"oeuvre": signets[0]["oeuvre"], "ajoute_le": 50}]
    assert signets[0]["oeuvre"]["titre"] == "Portal 2"


def test_catalogue_et_fiche(client):
    alice = _h(client, "alice")
    cat = client.get(f"/api/v1/serveurs/{G1}/catalogue?tri=moyenne", headers=alice).json()
    assert cat["total"] == 2  # Portal 2 n'est noté que par Carol, absente de G1
    assert [(e["oeuvre"]["titre"], e["moyenne"], e["nombre"]) for e in cat["elements"]] == [
        ("Matrix", 7.5, 2), ("Game of Thrones", 7.0, 1),
    ]
    trouve = client.get(f"/api/v1/serveurs/{G1}/catalogue?q=matr", headers=alice).json()
    assert [e["oeuvre"]["titre"] for e in trouve["elements"]] == ["Matrix"]

    fiche = client.get(f"/api/v1/serveurs/{G1}/oeuvres/1", headers=alice).json()
    assert fiche["moyenne"] == 7.5 and fiche["nombre"] == 2
    assert [(c["membre"]["nom"], c["note"]) for c in fiche["critiques"]] == [("Bob", 6), ("Alice", 9)]
    assert client.get(f"/api/v1/serveurs/{G1}/oeuvres/99", headers=alice).status_code == 404

    trouve = client.get("/api/v1/oeuvres?source=tmdb&source_id=603&type=movie", headers=alice).json()
    assert [o["id"] for o in trouve] == [1]
    membres = client.get(f"/api/v1/serveurs/{G1}/membres", headers=alice).json()
    assert [(mb["id"], mb["nom"]) for mb in membres] == [(str(ALICE), "Alice"), (str(BOB), "Bob")]


def test_listes(client):
    alice = _h(client, "alice")
    listes = client.get(f"/api/v1/serveurs/{G1}/listes", headers=alice).json()
    assert [(li["titre"], li["nombre"], li["types"]) for li in listes] == [("À voir", 1, ["movie", "tv"])]
    liste = client.get(f"/api/v1/serveurs/{G1}/listes/1", headers=alice).json()
    assert liste["proprietaire"]["nom"] == "Alice"
    assert [(e["oeuvre"]["titre"], e["ajoute_par"]["nom"]) for e in liste["oeuvres"]] == [("Game of Thrones", "Bob")]
    assert client.get(f"/api/v1/serveurs/{G2}/listes/1", headers=_h(client, "service")).status_code == 404


def test_tout_sous_api(client):
    assert client.get("/api/docs").status_code == 200
    assert client.get("/api/openapi.json").json()["info"]["title"] == "CRIT"
    from api.app import WEB
    if (WEB / "index.html").is_file():  # le site est un dépôt à part
        assert "text/html" in client.get("/").headers["content-type"]
        import re
        script = re.search(r'src="(/v/\w+/js/app\.js)"', client.get("/").text).group(1)
        assert "immutable" in client.get(script).headers["cache-control"]
        assert client.get("/js/app.js").headers["cache-control"] == "no-cache"
        assert client.get("/v/ancienne/crit.css").headers["cache-control"] == "no-cache"
        assert client.get("/v/x/../../README.md").status_code == 404
        page = client.get("/oeuvre/1").text
        assert "<title>Matrix (1999)</title>" in page and "Culte." in page and "vieilli" not in page
        assert "★★★★☆  7,5/10, 2 notes\nFilm · Wachowski · Action, Science-Fiction" in page
        # La couleur du type n'est que pour l'aperçu de Discord.
        assert 'name="theme-color" content="#08090a"' in page
        robot = client.get("/oeuvre/1", headers={"User-Agent": "Mozilla/5.0 (compatible; Discordbot/2.0)"}).text
        assert 'name="theme-color" content="#88beff"' in robot
        assert client.get("/carnet/signets").status_code == 200 and client.get("/nulle-part").status_code == 404
    for libre in ("/v1/sante", "/docs", "/openapi.json"):
        assert client.get(libre).status_code == 404


def test_moi_noms_des_serveurs_autorises(client):
    from core import Carnet

    async def enregistrer():
        db = await Database.ouvrir(client.app.state.db.chemin)
        try:
            carnet = Carnet(db)
            await carnet.save_guild_name(G1, "Premier nom")
            await carnet.save_guild_name(G1, "Ciné entre amis")
            await carnet.save_guild_name(G2, "Serveur privé")
        finally:
            await db.close()

    asyncio.run(enregistrer())
    moi = client.get("/api/v1/moi", headers=_h(client, "alice")).json()
    assert moi["serveurs"] == [str(G1)]
    assert moi["noms_serveurs"] == {str(G1): "Ciné entre amis"}


def test_connexion_web_discord(client, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    from api import discord_web

    async def identite(client_id, rappel, code, verif):
        assert code == "essai" and len(verif) >= 43
        return 123456789012345678

    monkeypatch.setattr(discord_web, "identite", identite)
    monkeypatch.setenv("DISCORD_CLIENT_ID", "123")
    origine = "https://crit.test"
    monkeypatch.setenv("CRIT_URL", origine)
    url = origine + "/auth/discord/"
    headers = {"origin": origine}
    assert client.post(url + "debut").status_code == 403
    debut = client.post(url + "debut", headers=headers)
    params = parse_qs(urlsplit(debut.json()["url"]).query)
    assert params["scope"] == ["identify"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["redirect_uri"] == [url + "callback"]
    retour = url + "callback?code=essai&state="
    assert client.get(retour + "faux", follow_redirects=False).headers["location"] == "/?discord=annule"
    assert client.get(retour + params["state"][0], follow_redirects=False).headers["location"] == "/?discord=ok"
    jeton = client.post(url + "fin", headers=headers).json()["jeton"]
    assert client.post(url + "fin", headers=headers).status_code == 400
    moi = client.get("/api/v1/moi", headers={"Authorization": "Bearer " + jeton}).json()
    assert moi["membre"]["id"] == "123456789012345678"
    assert "reviews:write" in moi["permissions"]


def test_catalogue_public(client):
    url = "/api/v1/catalogue"
    page = client.get(url).json()
    assert page["total"] == 3
    assert client.get(url + "?q=Matrix").json()["total"] == 1
    assert client.get(url + "?type=game").json()["elements"][0]["moyenne"] == 10
    avis = client.get(url + "/1").json()
    assert len(avis) == 2 and avis[0]["spoiler"]
    assert set(avis[0]) == {"motif", "couleur", "profil", "pseudo", "note", "commentaire", "spoiler", "modifiee_le"}
    assert client.get("/api/v1/profils/" + avis[0]["profil"]).json()["avis"]
    assert client.get(url + "/3").json()[0]["note"] == 10
    assert client.get("/api/v1/moi/listes").status_code == 401
    assert client.get("/api/v1/moi/listes", headers=_h(client, "alice")).json()[0]["serveur"] == str(G1)


def test_actions_carnet_web(client):
    from core.acces import LECTURE, creer_jeton

    async def session(uid):
        db = await Database.ouvrir(client.app.state.db.chemin)
        try:
            _, secret = await creer_jeton(db, user_id=uid, label="CRIT Web",
                                          permissions=" ".join((*LECTURE, "reviews:write", "session:web")))
            return {"Authorization": "Bearer " + secret}
        finally:
            await db.close()

    alice = asyncio.run(session(ALICE))
    bob = asyncio.run(session(BOB))
    moi = "/api/v1/moi"
    base = "/api/v1/serveurs/111/listes"
    for role in ("alice", "service"):
        assert client.put(moi + "/favoris/2", headers=_h(client, role)).status_code == 403
        assert client.delete(moi + "/notes/1", headers=_h(client, role)).status_code == 403
    assert client.get(moi + "/progression", headers=alice).json()["motifs"]
    assert client.put(moi + "/motif/inconnu", headers=alice).status_code == 403
    assert client.put(moi + "/motif/classique", headers=alice).status_code == 200
    assert client.put(moi + "/profil", headers=_h(client, "alice"), json={}).status_code == 403
    assert client.put(moi + "/profil", headers=alice, json={"couleur": "red"}).status_code == 422
    assert client.put(moi + "/profil", headers=alice, json={"alias": "Iris", "banniere": 1}).status_code == 200
    assert client.get(f"/api/v1/membres/{ALICE}", headers=alice).json()["style"]["alias"] == "Iris"
    assert client.get(f"/api/v1/membres/{BOB}", headers=bob).json()["style"]["alias"] == ""
    assert client.put(moi + "/signets/3", headers=alice).status_code == 204
    assert client.put(moi + "/favoris/3", headers=alice).status_code == 204
    cle = client.get(moi, headers=alice).json()["membre"]["profil"]
    public = "/api/v1/profils/" + cle
    assert client.get(public).json()["listes"] == []
    assert client.put(moi + "/profil", headers=bob, json={"listes":[1]}).status_code == 403
    assert client.put(moi + "/profil", headers=alice, json={"listes":[1]}).status_code == 200
    assert client.get(public).json()["listes"]
    assert client.get(public).json()["favoris"]
    assert client.get(moi + "/carnet/3", headers=alice).json() == {"favori": True, "signet": True, "note": None}
    assert client.put(moi + "/notes/3", headers=alice, json={"note": 0, "vu_le": "en_cours"}).status_code == 204
    assert client.get(moi + "/carnet/3", headers=alice).json() == {"favori": True, "signet": False, "note": 0}
    assert client.delete(moi + "/notes/3", headers=alice).status_code == 204
    assert client.delete(moi + "/favoris/3", headers=alice).status_code == 204
    assert client.get(moi + "/carnet/3", headers=alice).json()["favori"] is False
    data = {"titre": "Projections", "types": ["movie"]}
    identifiant = client.post(base, headers=alice, json=data).json()["id"]
    url = f"{base}/{identifiant}"
    assert client.put(url + "/oeuvres/1", headers=bob).status_code == 403
    assert client.delete(url, headers=bob).status_code == 403
    data.update(edition="members", editeurs=[str(BOB)])
    assert client.put(url, headers=alice, json=data).status_code == 200
    assert client.put(url + "/oeuvres/2", headers=bob).status_code == 422
    assert client.put(url + "/oeuvres/1", headers=bob).status_code == 204
    assert client.get(url, headers=alice).json()["nombre"] == 1
    assert client.delete(url + "/oeuvres/1", headers=bob).status_code == 204
    assert client.delete(url, headers=alice).status_code == 204


def test_vie_du_carnet(client):
    from core.acces import LECTURE, creer_jeton

    async def preparer_base():
        db = await Database.ouvrir(client.app.state.db.chemin)
        try:
            for note, media in ((8, 2), (8, 3)):
                await db.execute("INSERT INTO reviews(user_id,media_id,rating,created_at,updated_at) VALUES (?,?,?,60,60)",
                                 BOB, media, note)
            await db.execute("INSERT INTO reviews(user_id,media_id,rating,created_at,updated_at) VALUES (?,3,2,60,60)", ALICE)
            hit = '{"source":"tmdb","source_id":"603","media_type":"movie","title":"Matrix","year":1999}'
            await db.execute("INSERT INTO stream_links(guild_id,user_id,channel_id,hit_json,source,created_at) VALUES (?,?,1,?,'go',CAST(strftime('%s','now') AS INTEGER))", G1, BOB, hit)
            for uid in (ALICE, BOB):
                await db.execute("INSERT INTO stream_plans(guild_id,user_id,hit_json,starts_at,created_at) VALUES (?,?,?,CAST(strftime('%s','now') AS INTEGER)+999,0)", G1, uid, hit)
            return {qui: {"Authorization": "Bearer " + (await creer_jeton(
                db, user_id=uid, label="CRIT Web", permissions=" ".join((*LECTURE, "reviews:write", "session:web"))))[1]}
                for qui, uid in (("alice", ALICE), ("carol", CAROL))}
        finally:
            await db.close()

    h = asyncio.run(preparer_base())
    v1 = "/api/v1"
    for prive in ("quetes", "membres", "suggestions", "diffusions", "wrapped"):
        assert client.get(f"{v1}/moi/{prive}").status_code == 401
        assert client.get(f"{v1}/moi/{prive}", headers=_h(client, "alice")).status_code == 403
        assert client.get(f"{v1}/moi/{prive}", headers=h["alice"]).status_code == 200
    bilan = client.get(v1 + "/public/bilan").json()
    assert (bilan["oeuvres"], bilan["notes"], bilan["critiques"], bilan["membres"]) == (3, 7, 2, 3)
    assert sum(bilan["repartition"]) == 7

    quetes = client.get(v1 + "/moi/quetes", headers=h["alice"]).json()
    assert len(quetes["quetes"]) == 3 and quetes["relance"]
    assert client.post(v1 + "/moi/quetes/0/relance", headers=h["alice"]).json()["relance"] is False
    assert client.post(v1 + "/moi/quetes/1/relance", headers=h["alice"]).status_code == 409
    assert client.put(v1 + "/moi/titre?id=plume", headers=h["alice"]).status_code == 403

    membres = client.get(v1 + "/moi/membres", headers=h["alice"]).json()
    assert {m["membre"]["nom"] for m in membres} == {"Alice", "Bob"}  # Carol est sur un autre serveur
    bob = next(m for m in membres if not m["moi"])
    assert bob["affinite"]["communs"] == 3 and bob["affinite"]["desaccords"][0]["titre"] == "Portal 2"

    vues = client.get(v1 + "/moi/diffusions", headers=h["alice"]).json()
    assert vues["directs"][0]["oeuvre"] == 1 and len(vues["seances"]) == 2
    assert client.get(v1 + "/moi/diffusions", headers=h["carol"]).json() == {"directs": [], "seances": []}
    a_bob = next(s["id"] for s in vues["seances"] if not s["moi"])
    a_moi = next(s["id"] for s in vues["seances"] if s["moi"])
    assert client.put(f"{v1}/moi/seances/{a_bob}", headers=h["carol"]).status_code == 404
    assert client.put(f"{v1}/moi/seances/{a_moi}", headers=h["alice"]).status_code == 409
    assert client.put(f"{v1}/moi/seances/{a_bob}", headers=h["alice"]).status_code == 204
    suivie = next(s for s in client.get(v1 + "/moi/diffusions", headers=h["alice"]).json()["seances"] if s["id"] == a_bob)
    assert suivie["interesse"] and suivie["interesses"] == 1
    assert client.get(v1 + "/moi/wrapped?serveur=222", headers=h["alice"]).status_code in (200, 403)


def test_quetes_depuis_le_site(client):
    """Une note du site avance les quêtes comme sur Discord ; celle d'une application, non."""
    from api.vie_web import Quetes
    from core.acces import LECTURE, creer_jeton

    async def preparer_base():
        db = await Database.ouvrir(client.app.state.db.chemin)
        try:
            jeton = (await creer_jeton(db, user_id=BOB, label="CRIT Web",
                                       permissions=" ".join((*LECTURE, "reviews:write", "session:web"))))[1]
            ecrire = (await creer_jeton(db, user_id=BOB, label="Iocast",
                                        permissions=" ".join((*LECTURE, "reviews:write"))))[1]
            await Quetes(client.app.state.carnet).load_quests(BOB)
            for place, quete in enumerate(("rate3", "from_bookmark", "bookmark2")):
                await db.execute("UPDATE quest_slots SET quest_id=?, progress=0, done_week='' WHERE user_id=? AND slot=?",
                                 quete, BOB, place)
            return ({"Authorization": "Bearer " + j} for j in (jeton, ecrire))
        finally:
            await db.close()

    bob, iocast = client.portal.call(preparer_base)
    faits = lambda: [q["fait"] for q in client.get("/api/v1/moi/quetes", headers=bob).json()["quetes"]]
    xp = lambda: client.get("/api/v1/moi/progression", headers=bob).json()["xp"]
    noter = lambda qui, media, **plus: client.put(f"/api/v1/moi/notes/{media}", headers=qui, json={"note": 8, **plus})
    assert noter(iocast, 2).status_code == 204
    assert faits() == [0, 0, 0] and xp() == 0
    assert noter(bob, 3, commentaire="Bien").status_code == 204  # était en signet
    assert faits() == [1, 1, 0] and xp() >= 40
    assert noter(bob, 3, commentaire="Mieux").status_code == 204  # une modification ne compte pas
    assert faits() == [1, 1, 0]
    assert client.put("/api/v1/moi/signets/2", headers=bob).status_code == 204
    assert client.put("/api/v1/moi/signets/2", headers=bob).status_code == 204  # déjà en signet
    assert faits() == [1, 1, 1]


def test_symbole_de_profil(client):
    """Trois signes ; un ancien profil plus long, ou avec une forme et une police, se lit encore."""
    from api.modeles import StyleProfil

    ancien = StyleProfil.model_validate_json('{"symbole":"ABCDEF","forme":"cercle","typo":"mono"}')
    assert ancien.symbole == "ABC"
    assert not {"forme", "typo"} & set(ancien.model_dump())


def test_notes_d_un_jour(client):
    """Le calendrier du site : les notes du jour, à l'heure de Paris, de tous ou d'un membre."""
    from datetime import datetime
    from api.modeles import cle_profil
    from cogs.reviews.constants import PARIS_TZ

    async def dater():
        for uid, heure in ((ALICE, (3, 0, 5)), (BOB, (3, 23, 55)), (CAROL, (4, 0, 5))):
            quand = int(datetime(2026, 11, *heure, tzinfo=PARIS_TZ).timestamp())
            await client.app.state.db.execute("UPDATE reviews SET created_at=? WHERE user_id=? AND media_id IN (1, 3)", quand, uid)

    client.portal.call(dater)
    url = "/api/v1/public/jour/"
    jour = client.get(url + "2026-11-03").json()
    assert [(n["pseudo"], n["oeuvre"]["titre"]) for n in jour] == [("Bob", "Matrix"), ("Alice", "Matrix")]
    seul = client.get(url + "2026-11-03", params={"profil": cle_profil(ALICE)}).json()
    assert [n["pseudo"] for n in seul] == ["Alice"]
    assert len(client.get(url + "2026-11-04").json()) == 1
    assert client.get(url + "2026-11-05").json() == []
    assert client.get(url + "2026-11-03", params={"profil": "inconnu"}).status_code == 404
    assert client.get(url + "hier").status_code == 422
