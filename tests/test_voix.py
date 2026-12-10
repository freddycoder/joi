"""La voix de Joi (joi/voix.py), avec un faux AssemblyAI et un faux edge-tts : aucun appel réseau."""

import asyncio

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
                        "modele": None}.items():
        monkeypatch.setitem(monitoring.voix, cle, valeur)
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
