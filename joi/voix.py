"""La voix de Joi : synthèse vocale avec edge-tts (voix neuronales Microsoft, sans clé API)
ou, au choix, avec une voix d'AssemblyAI (par exemple une voix créée pour Joi dans le tableau de bord).

Comme dans la toute première version de Joi, les phrases courtes déjà prononcées sont
gardées en cache sur le disque pour ne pas les régénérer.

Le modèle d'AssemblyAI se choisit avec JOI_MODELE_TTS. Vide, c'est AssemblyAI qui décide, et son choix
peut changer d'un jour à l'autre : on lit donc dans sa réponse (en-tête X-TTS-Model) celui qui a
vraiment parlé, pour le montrer dans le monitoring.

Pour choisir entre deux modèles à l'oreille, sans micro ni cerveau :

    python -m joi.voix comparer assemblyai-tts-1 assemblyai-tts-1-1 [--phrase "…"]

Chaque modèle dit les mêmes phrases (heures, montants, adresses… : ce qu'une voix lit le plus mal) avec
la voix et la langue du .env, dans donnees/essais-voix/<modèle>/NN.mp3, avec un phrases.txt (le temps
et le texte de chacune). Environ 800 caractères par modèle, soit à peu près un cent américain chacun.
Ni le cache ni JOI_MODELE_TTS ne changent : le choix reste le tien.
"""

import argparse
import asyncio
import hashlib
import logging
import re
import statistics
import time
from datetime import datetime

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
# Le dernier refus d'AssemblyAI déjà dit en clair au journal (voir _noter_refus), ou None.
_refus_annonce: tuple | None = None


class RefusVoix(RuntimeError):
    """AssemblyAI refuse la demande telle qu'elle est faite (4xx : modèle inconnu, voix pas prête sur
    ce modèle, clé refusée…). Réessayer ne changera rien : c'est un réglage à corriger, pas une panne."""

    def __init__(self, statut: int, code: str, message: str):
        super().__init__(f"AssemblyAI TTS {statut} {code} : {message}".replace("  ", " "))
        self.statut, self.code, self.message = statut, code, message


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
        statut = reponse.status_code
        # 408 et 429 sont des 4xx qui passent tout seuls (délai, débit) : des pannes, pas des refus.
        if 400 <= statut < 500 and statut not in (408, 429):
            raise RefusVoix(statut, *_erreur_assemblyai(reponse))
        raise RuntimeError(f"AssemblyAI TTS {statut} : {reponse.text[:300]}")
    return reponse.content, reponse.headers.get("X-TTS-Model", "") or modele


def _erreur_assemblyai(reponse) -> tuple[str, str]:
    """(code, message) d'une réponse d'erreur d'AssemblyAI : du JSON {"code", "message"…}, sinon son texte."""
    try:
        corps = reponse.json()
        return str(corps.get("code") or "")[:60], str(corps.get("message") or corps.get("error") or "")[:300]
    except Exception:
        return "", reponse.text[:300]


def _noter_refus(refus: RefusVoix) -> None:
    """Un refus se répète à chaque phrase tant que le réglage n'est pas corrigé : on le dit une fois
    en clair (une erreur, avec le modèle et la voix demandés), puis on se tait jusqu'à ce qu'il change
    ou qu'une synthèse réussisse. Le monitoring garde le dernier."""
    global _refus_annonce
    modele = config.JOI_MODELE_TTS or "défaut d'AssemblyAI"
    quoi = f"{refus.statut} {refus.code}".strip()
    monitoring.voix["dernier_refus"] = (
        f"{datetime.now():%Y-%m-%d %H:%M} · {quoi} · modèle {modele} · voix {config.JOI_VOIX_ASSEMBLYAI}")
    cle = (refus.statut, refus.code, config.JOI_MODELE_TTS, config.JOI_VOIX_ASSEMBLYAI)
    if cle == _refus_annonce:
        log.debug("Voix AssemblyAI toujours refusée (%s), repli sur edge-tts.", quoi)
        return
    _refus_annonce = cle
    # Un 4xx peut aussi venir d'une seule phrase (texte refusé) : on ne dit pas que le réglage est faux.
    log.error("AssemblyAI refuse de parler (%s) avec la voix « %s » et le modèle « %s » : %s. Joi parle "
              "avec edge-tts en attendant. Si ça se répète, vérifie JOI_MODELE_TTS et JOI_VOIX_ASSEMBLYAI.",
              quoi, config.JOI_VOIX_ASSEMBLYAI, modele, refus.message.rstrip(". ") or "sans explication")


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
    global _refus_annonce
    if config.JOI_TTS == "assemblyai":
        try:
            audio, modele = await _assemblyai(texte, config.JOI_MODELE_TTS)
        except Exception as e:
            # Mieux vaut une autre voix que le silence : on se rabat sur edge-tts, sans mettre en cache.
            if isinstance(e, RefusVoix):
                _noter_refus(e)
            else:
                log.warning("Voix AssemblyAI indisponible, repli sur edge-tts : %s", e)
            monitoring.voix["replis"] += 1
            monitoring.voix["modele"] = None  # ce n'est plus un modèle d'AssemblyAI qui parle
            audio = await _edge(texte)
            _mesurer(debut, "edge (repli)")
            return audio
        _refus_annonce = None  # elle reparle : un prochain refus sera redit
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


# ---------- python -m joi.voix comparer ----------

# Ce qu'une voix lit le plus mal (heures, dates, montants, numéros, adresses, sigles), une phrase
# longue pour le souffle, et le ton de Joi. Les noms sont inventés.
PHRASES_ESSAI = [
    "Ton rendez-vous est à 8 h 30, et le suivant à 14 h 05.",
    "On est le jeudi 10 décembre 2026 ; la livraison est prévue le 1er février.",
    "La facture est de 1 249,50 $, taxes comprises, soit 12 % de moins que l'an passé.",
    "Tu peux rappeler Camille au 418 555-0142, poste 27.",
    "Le courriel vient de camille.tremblay@exemple.com, avec le devis n° 3 en pièce jointe.",
    "Il fait -5 °C dehors, et la planche fait 2,5 m sur 30 cm.",
    "Le PDF de la SAAQ parle de la TPS, de la TVQ et d'un NIP à 4 chiffres.",
    "Ce matin tu as parlé du plan de coupe avec Émile, puis de la teinture qui ne séchait pas assez vite, "
    "et tu voulais qu'on y revienne avant la fin de la journée, alors je te le rappelle maintenant.",
    "Hmm, attends… tu es sûr ? Moi, je trouve que c'est une très bonne idée !",
    "Je suis là. Prends ton temps, on regardera ça ensemble.",
]

_NOM_MODELE = re.compile(r"[a-z0-9][a-z0-9.-]{0,47}")


async def comparer(modeles: list[str], phrases: list[str]) -> list[dict]:
    """Fait dire les phrases à chaque modèle, dans donnees/essais-voix/<modèle>/NN.mp3, avec un
    phrases.txt (temps et texte de chaque numéro). Les essais d'avant d'un modèle sont remplacés dès
    qu'il a dit une première phrase : un modèle qui refuse ne les efface pas. Sans le cache, les
    compteurs ni le repli de la vraie voix : ici, un refus est un résultat. Au premier refus ou à la
    première panne, on passe au modèle suivant."""
    textes = [t for t in map(nettoyer, phrases) if re.search(r"\w", t)]
    resultats = []
    for modele in modeles:
        dossier = config.DOSSIER_DONNEES / "essais-voix" / modele
        dossier.mkdir(parents=True, exist_ok=True)
        lignes = []
        resultat = {"modele": modele, "servi": "", "dossier": dossier, "fichiers": 0, "durees_ms": [],
                    "caracteres": 0, "refus": None}
        resultats.append(resultat)
        for numero, texte in enumerate(textes, 1):
            debut = time.perf_counter()
            try:
                audio, resultat["servi"] = await _assemblyai(texte, modele)
            except Exception as e:
                # Un délai dépassé d'httpx n'a pas de message : son nom vaut mieux que rien.
                resultat["refus"] = str(e) or type(e).__name__
                break
            duree = round((time.perf_counter() - debut) * 1000)
            if not resultat["fichiers"]:
                for ancien in (*dossier.glob("*.mp3"), dossier / "phrases.txt"):
                    ancien.unlink(missing_ok=True)
            (dossier / f"{numero:02}.mp3").write_bytes(audio)
            lignes.append(f"{numero:02}  {duree:>5} ms  {texte}")
            resultat["durees_ms"].append(duree)
            resultat["fichiers"] += 1
            resultat["caracteres"] += len(texte)
        if lignes:
            (dossier / "phrases.txt").write_text("\n".join(lignes) + "\n", encoding="utf-8")
    return resultats


async def _comparer_et_fermer(modeles: list[str], phrases: list[str]) -> list[dict]:
    global _client
    try:
        return await comparer(modeles, phrases)
    finally:
        if _client is not None:
            await _client.aclose()
            _client = None


def _nom_de_modele(nom: str) -> str:
    # AssemblyAI veut des minuscules, et le nom sert de nom de dossier : rien d'autre ne passe.
    if not _NOM_MODELE.fullmatch(nom):
        raise argparse.ArgumentTypeError(f"« {nom} » n'est pas un nom de modèle (minuscules, chiffres, tirets)")
    return nom


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m joi.voix", description="Les essais de la voix de Joi.")
    commandes = parser.add_subparsers(dest="commande", required=True)
    quoi = ("Fait dire les mêmes phrases à plusieurs modèles d'AssemblyAI, pour choisir à l'oreille. "
            "Environ 800 caractères facturés par modèle (à peu près un cent américain chacun).")
    c = commandes.add_parser("comparer", help=quoi, description=quoi)
    c.add_argument("modeles", nargs="+", type=_nom_de_modele, help="ex. assemblyai-tts-1 assemblyai-tts-1-1")
    c.add_argument("--phrase", action="append", default=[], help="une phrase de plus (répétable)")
    choix = parser.parse_args(arguments)
    logging.basicConfig(level=logging.WARNING)
    if not config.ASSEMBLYAI_API_KEY:
        print("ASSEMBLYAI_API_KEY manquante dans .env : rien à comparer.")
        raise SystemExit(1)

    print(f"Voix « {config.JOI_VOIX_ASSEMBLYAI} », langue {config.JOI_LANGUE_ASSEMBLYAI or 'celle de la voix'}.")
    resultats = asyncio.run(_comparer_et_fermer(choix.modeles, PHRASES_ESSAI + choix.phrase))
    print(f"\n{'modèle demandé':24} {'a parlé':24} {'phrases':>8} {'médiane':>9} {'caractères':>11}")
    for r in resultats:
        mediane = f"{statistics.median(r['durees_ms']):.0f} ms" if r["durees_ms"] else "—"
        print(f"{r['modele']:24} {r['servi'] or '—':24} {r['fichiers']:>8} {mediane:>9} {r['caracteres']:>11}")
        if r["refus"] is not None:
            print(f"  arrêté : {r['refus']}")
    print(f"\nÀ écouter dans {config.DOSSIER_DONNEES / 'essais-voix'} : un dossier par modèle, mêmes numéros, "
          "et phrases.txt pour le temps et le texte de chacune.")
    print("Le temps est celui d'une phrase entière, comme quand Joi parle. Pour retenir un modèle : "
          "JOI_MODELE_TTS dans .env.")


if __name__ == "__main__":
    main()
