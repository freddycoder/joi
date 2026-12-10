"""La voix de Joi : synthèse vocale avec edge-tts (voix neuronales Microsoft, sans clé API)
ou, au choix, avec une voix d'AssemblyAI (par exemple une voix créée pour Joi dans le tableau de bord).

Comme dans la toute première version de Joi, les phrases courtes déjà prononcées sont
gardées en cache sur le disque pour ne pas les régénérer.

Le modèle d'AssemblyAI se choisit avec JOI_MODELE_TTS. Vide, c'est AssemblyAI qui décide, et son choix
peut changer d'un jour à l'autre : on lit donc dans sa réponse (en-tête X-TTS-Model) celui qui a
vraiment parlé, pour le montrer dans le monitoring.
"""

import hashlib
import logging
import re
import time

import edge_tts
import httpx

from . import config, monitoring

log = logging.getLogger("joi.voix")

LONGUEUR_MAX_CACHE = 120
URL_TTS_ASSEMBLYAI = "https://tts.us.assemblyai.com/v1/speech"

EMOJIS = re.compile("[\U0001F000-\U0001FAFF☀-➿️‍]")
MARKDOWN = re.compile(r"[*_#`>|~]+")
# Une puce de liste : un tiret ou un point en début de ligne, après une ponctuation ou entre deux
# espaces, et suivi d'une espace. Les traits d'union (« peut-être », « dis-moi ») et le signe
# moins (« -5 ») ne sont pas suivis d'une espace : ils restent. Le point « • » part toujours.
PUCES = re.compile(r"(^|[\s:.;!?])[-–](?=\s)|•", re.M)

_client: httpx.AsyncClient | None = None


def nettoyer(texte: str) -> str:
    """Retire ce qui ne se prononce pas (emojis, symboles markdown, puces de liste)."""
    texte = EMOJIS.sub("", texte)
    texte = MARKDOWN.sub("", texte)
    texte = PUCES.sub(r"\1", texte)
    return re.sub(r"\s+", " ", texte).strip()


def _signature() -> str:
    """Ce qui distingue une voix d'une autre, pour ne pas mélanger leurs caches."""
    if config.JOI_TTS == "assemblyai":
        signature = f"assemblyai|{config.JOI_VOIX_ASSEMBLYAI}|{config.JOI_LANGUE_ASSEMBLYAI}"
        # Deux modèles n'ont pas le même timbre : chacun son cache. Sans modèle réglé, la signature
        # reste celle d'avant ce réglage, pour ne pas jeter le cache de qui ne règle rien.
        return f"{signature}|{config.JOI_MODELE_TTS}" if config.JOI_MODELE_TTS else signature
    return f"{config.JOI_VOIX}|{config.JOI_DEBIT}"


async def _edge(texte: str) -> bytes:
    communication = edge_tts.Communicate(texte, config.JOI_VOIX, rate=config.JOI_DEBIT)
    audio = bytearray()
    async for morceau in communication.stream():
        if morceau["type"] == "audio":
            audio += morceau["data"]
    return bytes(audio)


async def _assemblyai(texte: str, modele: str = "") -> tuple[bytes, str]:
    """L'audio de la phrase, et le modèle qui l'a dite d'après AssemblyAI (« » s'il ne le dit pas).
    modele vide : on n'envoie pas de model_id, AssemblyAI prend son modèle par défaut."""
    global _client
    if _client is None:
        # Un seul client : la connexion reste ouverte d'une phrase à l'autre.
        _client = httpx.AsyncClient(
            headers={"Authorization": config.ASSEMBLYAI_API_KEY}, timeout=httpx.Timeout(30)
        )
    corps = {
        "text": texte,
        "voice_id": config.JOI_VOIX_ASSEMBLYAI,
        "encoding": "mp3",
        "sample_rate": 24000,
        "stream": False,
    }
    if config.JOI_LANGUE_ASSEMBLYAI:
        corps["language"] = config.JOI_LANGUE_ASSEMBLYAI
    if modele:
        corps["model_id"] = modele
    reponse = await _client.post(URL_TTS_ASSEMBLYAI, json=corps)
    if reponse.status_code != 200:
        raise RuntimeError(f"AssemblyAI TTS {reponse.status_code} : {reponse.text[:300]}")
    return reponse.content, reponse.headers.get("X-TTS-Model", "") or modele


async def synthetiser(texte: str, infos: dict | None = None) -> bytes:
    """Retourne l'audio MP3 de la phrase, ou b"" s'il n'y a rien à dire.
    infos reçoit « cache » (déjà synthétisée) et « duree_s », pour la mesure de la latence."""
    debut = time.perf_counter()
    infos = {} if infos is None else infos
    texte = nettoyer(texte)
    if not re.search(r"\w", texte):
        return b""

    cle = hashlib.sha1(f"{_signature()}|{texte}".encode()).hexdigest()
    fichier = config.DOSSIER_VOIX / f"{cle}.mp3"
    if fichier.exists():
        monitoring.voix["cache"] += 1
        infos.update(cache=True, duree_s=time.perf_counter() - debut)
        return fichier.read_bytes()

    infos["cache"] = False
    try:
        return await _synthetiser(texte, fichier, debut)
    finally:
        infos["duree_s"] = time.perf_counter() - debut


async def _synthetiser(texte: str, fichier, debut: float) -> bytes:
    if config.JOI_TTS == "assemblyai":
        try:
            audio, modele = await _assemblyai(texte, config.JOI_MODELE_TTS)
        except Exception as e:
            # Mieux vaut une autre voix que le silence : on se rabat sur edge-tts, sans mettre en cache.
            log.warning("Voix AssemblyAI indisponible, repli sur edge-tts : %s", e)
            monitoring.voix["replis"] += 1
            monitoring.voix["modele"] = None  # ce n'est plus un modèle d'AssemblyAI qui parle
            audio = await _edge(texte)
            _mesurer(debut, "edge (repli)")
            return audio
        monitoring.voix["modele"] = modele or None
        _mesurer(debut, f"assemblyai ({modele})" if modele else "assemblyai")
    else:
        audio = await _edge(texte)
        _mesurer(debut, config.JOI_TTS)

    if len(texte) <= LONGUEUR_MAX_CACHE and audio:
        fichier.write_bytes(audio)
    return audio


def _mesurer(debut: float, moteur: str) -> None:
    monitoring.voix["syntheses"] += 1
    monitoring.voix["derniere_ms"] = round((time.perf_counter() - debut) * 1000)
    monitoring.voix["moteur"] = moteur
