"""La voix de Joi (joi/voix.py), avec un faux AssemblyAI et un faux edge-tts : aucun appel réseau."""

import asyncio
import logging

import pytest

from joi import config, monitoring, voix


class FausseReponse:
    def __init__(self, status_code=200, content=b"mp3", headers=None, json_=None, text=""):
        self.status_code, self.content, self.headers = status_code, content, headers or {}
        self._json, self.text = json_, text

    def json(self):
        if self._json is None:
            raise ValueError("pas de JSON")
        return self._json


class FauxClient:
    """Tient lieu de voix._client : garde les corps envoyés, répond ce qu'on lui a dit de répondre."""

    def __init__(self, reponse=None):
        self.corps: list[dict] = []
        self.reponse = reponse
        self.refuses: set[str] = set()  # les modèles qui refusent la voix
        self.panne: Exception | None = None  # levée à la place de la réponse

    async def post(self, url, json):
        self.corps.append(json)
        if self.panne is not None:
            raise self.panne
        if self.reponse is not None:
            return self.reponse
        if json.get("model_id") in self.refuses:
            return refus()
        # Comme AssemblyAI : l'en-tête X-TTS-Model nomme le modèle demandé, sinon celui par défaut.
        modele = json.get("model_id", "assemblyai-tts-1-1")
        return FausseReponse(content=f"mp3 de {modele}".encode(), headers={"X-TTS-Model": modele})

    async def aclose(self):
        pass


@pytest.fixture
def assemblyai(monkeypatch):
    client = FauxClient()
    monkeypatch.setattr(voix, "_client", client)
    monkeypatch.setattr(config, "JOI_TTS", "assemblyai")
    monkeypatch.setattr(config, "JOI_VOIX_ASSEMBLYAI", "voix-d-essai")
    monkeypatch.setattr(config, "JOI_LANGUE_ASSEMBLYAI", "french")
    monkeypatch.setattr(config, "JOI_MODELE_TTS", "")
    for cle, valeur in {"syntheses": 0, "cache": 0, "replis": 0, "derniere_ms": None, "moteur": None,
                        "modele": None, "dernier_refus": None}.items():
        monkeypatch.setitem(monitoring.voix, cle, valeur)
    monkeypatch.setattr(voix, "_refus_annonce", None)
    return client


def dire(texte: str) -> bytes:
    return asyncio.run(voix.synthetiser(texte))


# --- Le modèle (JOI_MODELE_TTS) -----------------------------------------------------------------

def test_sans_modele_rien_n_est_envoye_et_la_signature_ne_change_pas(assemblyai):
    dire("Bonjour.")
    assert "model_id" not in assemblyai.corps[0]
    assert assemblyai.corps[0]["voice_id"] == "voix-d-essai"
    # La signature d'avant ce réglage : le cache de qui ne règle rien reste valable.
    assert voix._signature() == "assemblyai|voix-d-essai|french"


def test_avec_un_modele_il_est_envoye_et_change_la_signature(assemblyai, monkeypatch):
    monkeypatch.setattr(config, "JOI_MODELE_TTS", "assemblyai-tts-1")
    dire("Bonjour.")
    assert assemblyai.corps[0]["model_id"] == "assemblyai-tts-1"
    assert voix._signature() == "assemblyai|voix-d-essai|french|assemblyai-tts-1"


def test_le_cache_ne_melange_pas_deux_modeles(assemblyai, monkeypatch):
    monkeypatch.setattr(config, "JOI_MODELE_TTS", "assemblyai-tts-1")
    assert dire("Bonjour.") == b"mp3 de assemblyai-tts-1"
    monkeypatch.setattr(config, "JOI_MODELE_TTS", "assemblyai-tts-1-1")
    assert dire("Bonjour.") == b"mp3 de assemblyai-tts-1-1"  # pas la phrase gardée pour l'autre modèle
    assert len(assemblyai.corps) == 2 and len(list(config.DOSSIER_VOIX.glob("*.mp3"))) == 2
    # Et chacun retrouve la sienne, sans rien redemander.
    monkeypatch.setattr(config, "JOI_MODELE_TTS", "assemblyai-tts-1")
    assert dire("Bonjour.") == b"mp3 de assemblyai-tts-1"
    assert len(assemblyai.corps) == 2 and monitoring.voix["cache"] == 1


def test_le_monitoring_montre_le_modele_qui_a_vraiment_servi(assemblyai):
    dire("Bonjour.")  # rien de réglé : c'est AssemblyAI qui dit lequel a parlé
    assert monitoring.voix["modele"] == "assemblyai-tts-1-1"
    assert monitoring.voix["moteur"] == "assemblyai (assemblyai-tts-1-1)"


def test_sans_en_tete_on_montre_le_modele_demande_ou_rien(assemblyai, monkeypatch):
    assemblyai.reponse = FausseReponse()  # une réponse qui ne nomme pas son modèle
    dire("Bonjour.")
    assert monitoring.voix["modele"] is None and monitoring.voix["moteur"] == "assemblyai"
    monkeypatch.setattr(config, "JOI_MODELE_TTS", "assemblyai-tts-1")
    dire("Bonsoir.")
    assert monitoring.voix["modele"] == "assemblyai-tts-1"
    assert monitoring.voix["moteur"] == "assemblyai (assemblyai-tts-1)"


def test_le_moteur_edge_ne_parle_pas_de_modele(assemblyai, monkeypatch):
    async def edge(texte):
        return b"mp3 edge"

    monkeypatch.setattr(voix, "_edge", edge)
    monkeypatch.setattr(config, "JOI_TTS", "edge")
    monkeypatch.setattr(config, "JOI_MODELE_TTS", "assemblyai-tts-1")
    assert dire("Bonjour.") == b"mp3 edge"
    assert voix._signature() == f"{config.JOI_VOIX}|{config.JOI_DEBIT}"
    assert monitoring.voix["moteur"] == "edge" and assemblyai.corps == []


def test_les_parametres_affichent_le_modele(assemblyai, monkeypatch):
    def modele_affiche():
        groupe = next(g for g in monitoring.parametres() if g["titre"] == "Voix")
        return next(l["valeur"] for l in groupe["lignes"] if l["nom"] == "Modèle")

    assert modele_affiche() == "défaut d'AssemblyAI"
    monkeypatch.setattr(config, "JOI_MODELE_TTS", "assemblyai-tts-1-1")
    assert modele_affiche() == "assemblyai-tts-1-1"


# --- Un refus d'AssemblyAI (4xx) : repli sur edge-tts, dit une fois en clair ---------------------

def refus(code="voice_not_paired", statut=422):
    return FausseReponse(statut, b"", json_={
        "code": code, "message": "Voice voix-d-essai has no ready pairing with model assemblyai-tts-1-1.",
        "param": "model_id", "retryable": False})


@pytest.fixture
def edge(monkeypatch):
    async def faux_edge(texte):
        return b"mp3 edge"

    monkeypatch.setattr(voix, "_edge", faux_edge)


def erreurs(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "joi.voix" and r.levelno >= logging.ERROR]


def test_un_refus_se_rabat_sur_edge_et_se_dit_une_seule_fois(assemblyai, edge, monkeypatch, caplog):
    monkeypatch.setattr(config, "JOI_MODELE_TTS", "assemblyai-tts-1-1")
    assemblyai.reponse = refus()
    with caplog.at_level(logging.DEBUG, logger="joi.voix"):
        assert [dire(p) for p in ("Bonjour.", "Ça va ?", "Bonne nuit.")] == [b"mp3 edge"] * 3
    assert len(assemblyai.corps) == 3  # elle réessaie à chaque phrase : le réglage peut être corrigé
    assert list(config.DOSSIER_VOIX.glob("*.mp3")) == []  # la voix de repli n'entre pas dans le cache
    assert monitoring.voix["replis"] == 3 and monitoring.voix["moteur"] == "edge (repli)"
    # Une seule ligne en clair, avec de quoi corriger : le code, le modèle et la voix demandés.
    message, = erreurs(caplog)
    assert "422 voice_not_paired" in message and "assemblyai-tts-1-1" in message and "voix-d-essai" in message
    assert "voice_not_paired" in monitoring.voix["dernier_refus"]
    assert "assemblyai-tts-1-1" in monitoring.voix["dernier_refus"]


def test_un_refus_sans_modele_regle_parle_du_modele_par_defaut(assemblyai, edge, caplog):
    assemblyai.reponse = FausseReponse(401, b"", text="Unauthorized")  # pas de JSON : on garde le texte
    with caplog.at_level(logging.DEBUG, logger="joi.voix"):
        assert dire("Bonjour.") == b"mp3 edge"
    message, = erreurs(caplog)
    assert "401" in message and "Unauthorized" in message and "défaut d'AssemblyAI" in message


def test_un_refus_est_redit_apres_une_synthese_reussie_ou_s_il_change(assemblyai, edge, caplog):
    with caplog.at_level(logging.DEBUG, logger="joi.voix"):
        assemblyai.reponse = refus()
        dire("Un.")
        assemblyai.reponse = refus("voice_expired")  # un autre refus : une autre ligne
        dire("Deux.")
        assemblyai.reponse = None  # AssemblyAI accepte de nouveau
        assert dire("Trois.") == b"mp3 de assemblyai-tts-1-1"
        assemblyai.reponse = refus("voice_expired")
        dire("Quatre.")
    assert [("voice_not_paired" in m, "voice_expired" in m) for m in erreurs(caplog)] == [
        (True, False), (False, True), (False, True)]
    assert "voice_expired" in monitoring.voix["dernier_refus"]  # le dernier reste affiché


@pytest.mark.parametrize("statut", [408, 429, 500, 503])
def test_une_panne_passagere_n_est_pas_un_refus(assemblyai, edge, caplog, statut):
    assemblyai.reponse = FausseReponse(statut, b"", json_={"code": "at_capacity", "message": "Réessaie."})
    with caplog.at_level(logging.DEBUG, logger="joi.voix"):
        assert dire("Bonjour.") == b"mp3 edge"
    assert erreurs(caplog) == [] and monitoring.voix["dernier_refus"] is None
    assert monitoring.voix["replis"] == 1


# --- nettoyer : ce qui ne se prononce pas ---------------------------------------------------------

@pytest.mark.parametrize("texte, attendu", [
    ("**Bonjour** 😊 _toi_", "Bonjour toi"),
    ("# Titre\n`code` > citation", "Titre code citation"),
    ("Voici :\n- un\n- deux\n• trois", "Voici : un deux trois"),
    ("Peut-être, dis-moi : il fait -5 ce matin.", "Peut-être, dis-moi : il fait -5 ce matin."),
    ("Rendez-vous à 8 h 30 – salle 2.", "Rendez-vous à 8 h 30 salle 2."),
    ("  trop    d'espaces \n ici ", "trop d'espaces ici"),
])
def test_nettoyer(texte, attendu):
    assert voix.nettoyer(texte) == attendu


@pytest.mark.parametrize("texte", ["", "   ", "😊", "**", "- …"])
def test_rien_a_dire_ne_demande_aucune_synthese(assemblyai, texte):
    assert dire(texte) == b"" and assemblyai.corps == []


# --- python -m joi.voix comparer : deux modèles à l'oreille ---------------------------------------

def comparer(modeles, phrases=("Il est 8 h 30.", "Ça coûte **1 249,50 $**.")):
    return asyncio.run(voix.comparer(list(modeles), list(phrases)))


def test_comparer_ecrit_les_phrases_de_chaque_modele_sans_toucher_au_cache(assemblyai, monkeypatch):
    monkeypatch.setattr(config, "JOI_MODELE_TTS", "assemblyai-tts-1")
    resultats = comparer(["assemblyai-tts-1", "assemblyai-tts-1-1"])
    essais = config.DOSSIER_DONNEES / "essais-voix"
    for modele in ("assemblyai-tts-1", "assemblyai-tts-1-1"):
        assert sorted(f.name for f in (essais / modele).iterdir()) == ["01.mp3", "02.mp3", "phrases.txt"]
        assert (essais / modele / "01.mp3").read_bytes() == f"mp3 de {modele}".encode()
    # Chaque modèle a reçu les deux phrases, nettoyées comme quand Joi parle, avec la voix du .env.
    assert [(c["model_id"], c["text"]) for c in assemblyai.corps] == [
        (m, t) for m in ("assemblyai-tts-1", "assemblyai-tts-1-1") for t in ("Il est 8 h 30.", "Ça coûte 1 249,50 $.")]
    assert {c["voice_id"] for c in assemblyai.corps} == {"voix-d-essai"}
    assert [(r["modele"], r["servi"], r["fichiers"], r["refus"]) for r in resultats] == [
        ("assemblyai-tts-1", "assemblyai-tts-1", 2, None), ("assemblyai-tts-1-1", "assemblyai-tts-1-1", 2, None)]
    assert all(len(r["durees_ms"]) == 2 for r in resultats) and resultats[0]["caracteres"] == 34
    # Derrière chaque numéro : son temps et son texte, pour savoir ce qu'on écoute.
    lignes = (essais / "assemblyai-tts-1" / "phrases.txt").read_text(encoding="utf-8").splitlines()
    assert [(l[:2], l.endswith(t)) for l, t in zip(lignes, ("Il est 8 h 30.", "Ça coûte 1 249,50 $."))] == [
        ("01", True), ("02", True)] and all(" ms " in l for l in lignes)
    # Ni le cache, ni le réglage, ni les compteurs de la vraie voix ne bougent.
    assert list(config.DOSSIER_VOIX.glob("*.mp3")) == [] and config.JOI_MODELE_TTS == "assemblyai-tts-1"
    assert monitoring.voix["syntheses"] == 0 and monitoring.voix["moteur"] is None


def test_comparer_dit_quel_modele_refuse_la_voix_et_continue_avec_les_autres(assemblyai):
    assemblyai.refuses = {"assemblyai-tts-1-1"}
    refuse, accepte = comparer(["assemblyai-tts-1-1", "assemblyai-tts-1"])
    assert refuse["fichiers"] == 0 and "voice_not_paired" in refuse["refus"]
    assert accepte["fichiers"] == 2 and accepte["refus"] is None
    # Une seule demande au modèle qui refuse : inutile de payer dix refus.
    assert [c["model_id"] for c in assemblyai.corps].count("assemblyai-tts-1-1") == 1
    assert monitoring.voix["dernier_refus"] is None  # un essai n'est pas un refus de la vraie voix


def test_comparer_remplace_les_essais_d_avant(assemblyai):
    comparer(["assemblyai-tts-1"], ["Un.", "Deux.", "Trois."])
    comparer(["assemblyai-tts-1"], ["Un seul."])
    dossier = config.DOSSIER_DONNEES / "essais-voix" / "assemblyai-tts-1"
    assert sorted(f.name for f in dossier.iterdir()) == ["01.mp3", "phrases.txt"]
    assert dossier.joinpath("phrases.txt").read_text(encoding="utf-8").count("\n") == 1


def test_comparer_garde_les_essais_d_avant_si_le_modele_ne_repond_plus(assemblyai):
    comparer(["assemblyai-tts-1"], ["Un.", "Deux."])
    assemblyai.refuses = {"assemblyai-tts-1"}
    comparer(["assemblyai-tts-1"], ["Un seul."])
    dossier = config.DOSSIER_DONNEES / "essais-voix" / "assemblyai-tts-1"
    assert sorted(f.name for f in dossier.iterdir()) == ["01.mp3", "02.mp3", "phrases.txt"]


def test_la_commande_dit_aussi_une_panne_sans_message(assemblyai, monkeypatch, capsys):
    class DelaiDepasse(Exception):  # comme httpx.ReadTimeout : str() vide
        pass

    monkeypatch.setattr(config, "ASSEMBLYAI_API_KEY", "cle-de-test")
    assemblyai.panne = DelaiDepasse()
    voix.main(["comparer", "assemblyai-tts-1"])
    assert "arrêté : DelaiDepasse" in capsys.readouterr().out


def test_la_commande_refuse_sans_cle_et_les_noms_de_modele_douteux(assemblyai, monkeypatch, capsys):
    monkeypatch.setattr(config, "ASSEMBLYAI_API_KEY", "")
    with pytest.raises(SystemExit) as arret:
        voix.main(["comparer", "assemblyai-tts-1"])
    assert arret.value.code == 1 and "ASSEMBLYAI_API_KEY" in capsys.readouterr().out
    monkeypatch.setattr(config, "ASSEMBLYAI_API_KEY", "cle-de-test")
    for nom in ("AssemblyAI-TTS-1-1", "../ailleurs", ""):  # AssemblyAI veut des minuscules ; et c'est un nom de dossier
        with pytest.raises(SystemExit) as arret:
            voix.main(["comparer", nom])
        assert arret.value.code == 2
    assert assemblyai.corps == []


def test_la_commande_compare_et_ajoute_les_phrases_demandees(assemblyai, monkeypatch, capsys):
    monkeypatch.setattr(config, "ASSEMBLYAI_API_KEY", "cle-de-test")
    assemblyai.refuses = {"assemblyai-tts-2"}
    voix.main(["comparer", "assemblyai-tts-1", "assemblyai-tts-2", "--phrase", "Une phrase de plus."])
    sortie = capsys.readouterr().out
    assert len(assemblyai.corps) == len(voix.PHRASES_ESSAI) + 1 + 1  # tout pour l'un, un refus pour l'autre
    assert assemblyai.corps[len(voix.PHRASES_ESSAI)]["text"] == "Une phrase de plus."
    assert "voice_not_paired" in sortie and "essais-voix" in sortie
    assert voix._client is None  # la connexion est fermée en partant
