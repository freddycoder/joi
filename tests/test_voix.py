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

    async def post(self, url, json):
        self.corps.append(json)
        if self.reponse is not None:
            return self.reponse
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
