# Plan : choisir le modèle de la voix AssemblyAI (TTS-1.1)

Décidé le 2026-12-10, après l'annonce d'AssemblyAI-TTS-1.1 (`assemblyai-tts-1-1`). Prévu pour **une courte
session de code**, sur une branche `modele-tts`, avec une seule PR. Trois parties, dans l'ordre ; la
partie 3 (comparer à l'oreille) peut être laissée de côté sans rien casser.

## Constats (2026-12-10)

- Joi parle déjà par AssemblyAI (`JOI_TTS=assemblyai` dans `.env`, avec une voix créée dans le tableau de
  bord). `joi/voix.py` (`_assemblyai`) n'envoie pas de `model_id` : c'est AssemblyAI qui choisit le
  modèle. D'après sa documentation (lue par une recherche web le 2026-12-10, pas essayée avec la clé), une
  requête sans `model_id` passe sur `assemblyai-tts-1-1`. **Joi ne sait donc pas quel modèle parle**, et
  il peut changer sans qu'on le voie.
- **Le cache mélange les modèles.** La clé du cache (`voix._signature()`) contient le moteur, la voix et
  la langue, pas le modèle. Les phrases courtes déjà dans `donnees/voix/` gardent le son de l'ancien
  modèle : Joi peut passer d'un timbre à l'autre dans la même réponse.
- **La voix créée n'est peut-être pas prête sur 1.1.** La documentation parle de voix « prêtes sur
  `assemblyai-tts-1` seulement ». Pas vérifié pour la voix de Joi. Si le nouveau modèle la refuse, chaque
  phrase se rabat sur edge-tts (`_synthetiser`), avec un simple avertissement au journal.
- **La latence n'est pas l'enjeu.** Le 2026-11-30, la synthèse prend 0,2 à 0,6 s sur des totaux de 1,3 à
  5,5 s ; le cerveau en prend 1 à 4,6. Les « 60 ms » annoncés valent pour le streaming, que Joi n'utilise
  pas (`"stream": False`, une phrase entière à la fois).
- Ce qui peut vraiment s'entendre : le naturel de la voix, et la lecture des nombres, des heures et des
  montants (Joi lit des dates et des courriels à voix haute). À juger à l'oreille.
- Le prix est le même (15 $ US par million de caractères) ; les 25 langues et le filigrane ne changent
  rien pour Joi.

## Règles pour la session

- Ne pas toucher au `.env` de l'utilisateur : la nouvelle variable est vide par défaut (comportement
  actuel), documentée dans `.env.example`, et c'est lui qui choisit le modèle après avoir écouté.
- Les tests ne touchent jamais `donnees/` ni le réseau (voir `tests/conftest.py`).
- Ne pas vider `donnees/voix/` sans le lui demander.
- Style du projet : français, docstrings qui expliquent le pourquoi, pas de vrais noms de personnes.
  README et `.env.example` à jour.

## À vérifier au début (ne pas se fier à ce plan)

Dans la documentation d'AssemblyAI (`docs/tts/api-reference/http-api/create-speech` et
`docs/tts/getting-started/select-the-model`) :

- `model_id` est bien un champ du corps JSON de `POST /v1/speech`, en minuscules
  (`assemblyai-tts-1`, `assemblyai-tts-1-1`) ;
- le modèle par défaut quand on ne l'envoie pas (la référence HTTP dit « le modèle par défaut de la
  langue », la page de démarrage dit 1.1 partout) ;
- si la réponse dit quel modèle a servi (en-tête ou autre) ; si oui, le noter dans le monitoring ;
- le code et le message d'erreur quand une voix n'est pas prête sur le modèle demandé.

Dans le tableau de bord (l'utilisateur) : la voix de Joi est-elle prête sur 1.1 ?

---

## Partie 1 : `JOI_MODELE_TTS`

1. `joi/config.py` : `JOI_MODELE_TTS = os.getenv("JOI_MODELE_TTS", "").strip().lower()`. Vide : on
   n'envoie rien, AssemblyAI choisit (comme aujourd'hui). Pas de liste fermée de valeurs : un nouveau
   modèle doit pouvoir s'essayer sans changer le code.
2. `joi/voix.py`, `_assemblyai` : si la variable n'est pas vide, `corps["model_id"] = config.JOI_MODELE_TTS`.
3. `_signature()` : ajouter le modèle à la signature AssemblyAI **quand il est défini**. Vide, la
   signature ne change pas : le cache actuel reste valable pour qui ne règle rien.
4. Monitoring : `monitoring.parametres()` montre « Modèle » dans le groupe de la voix (« défaut
   d'AssemblyAI » si vide), et `_mesurer` note le moteur avec le modèle (« assemblyai (assemblyai-tts-1-1) »).
   Si la réponse d'AssemblyAI nomme le modèle servi, c'est celui-là qu'on montre.
5. `.env.example` : la variable, vide, avec les deux valeurs connues et une phrase sur le cache.
6. README : la ligne de `joi/voix.py` et la section des réglages de la voix.

## Partie 2 : un refus qui se voit, et des tests

1. Dans `_synthetiser`, le repli sur edge-tts reste (mieux vaut une autre voix que le silence), mais un
   refus du modèle ou de la voix (4xx) ne doit pas passer pour une panne passagère : le dire une fois en
   clair au journal technique, avec le modèle et la voix demandés, et le garder dans le monitoring
   (`monitoring.voix["dernier_refus"]`), au lieu d'un avertissement identique à chaque phrase.
2. `tests/test_voix.py` (il n'y a aucun test de `voix.py` aujourd'hui), avec un faux client à la place
   de `voix._client` :
   - sans `JOI_MODELE_TTS`, le corps envoyé n'a pas de `model_id` et la signature est celle d'avant ;
   - avec, le corps le contient et la signature change (deux modèles, deux fichiers de cache) ;
   - une phrase en cache pour un modèle n'est pas resservie pour l'autre ;
   - un 4xx : repli sur edge (faux `_edge`), rien n'est mis en cache, le refus est noté une seule fois ;
   - `nettoyer` : emojis, markdown, puces, et les traits d'union qui restent (pendant qu'on y est).

## Partie 3 : comparer à l'oreille

Une commande sans micro, sur le modèle de `joi.banc` : `.venv\Scripts\python -m joi.voix comparer
assemblyai-tts-1 assemblyai-tts-1-1`.

- Elle synthétise une dizaine de phrases avec chaque modèle, sans passer par le cache, et les écrit dans
  `donnees/essais-voix/<modèle>/NN.mp3`, avec le temps de synthèse de chacune.
- Les phrases visent ce que l'annonce promet : une heure (« 8 h 30 »), une date, un montant
  (« 1 249,50 $ »), un pourcentage, un numéro de téléphone, une adresse courriel, un sigle, une phrase
  longue, une phrase tendre du ton de Joi. Noms fictifs seulement. `--phrase "…"` pour en ajouter une.
- Elle utilise la voix et la langue du `.env`, et dit clairement si un modèle refuse la voix.
- Coût : environ 800 caractères par modèle, soit à peu près un cent américain. Le dire dans l'aide.
  (Ce plan disait d'abord « une fraction de cent » : corrigé pendant la session, voir « État ».)
- Elle ne change ni `JOI_MODELE_TTS` ni le cache.

## Après le code (l'utilisateur)

1. Lancer la comparaison, écouter, choisir.
2. Mettre `JOI_MODELE_TTS` dans `.env`. Les anciens fichiers de `donnees/voix/` ne sont plus lus (leur
   signature n'a pas le modèle) : ils peuvent être effacés pour libérer la place.
3. Si la voix créée n'est pas prête sur 1.1 : la refaire dans le tableau de bord, ou rester sur
   `assemblyai-tts-1` en le nommant.

## Hors de portée

- **La synthèse en streaming** (WebSocket `wss://tts.us.assemblyai.com/v1/ws`) : il faudrait changer
  `voix.py`, le protocole de `serveur.py`, la lecture dans `frontend/app.js` et le cache, pour gagner
  environ 0,3 s sur des réponses de 2 à 5 s. À revoir seulement si le cerveau devient beaucoup plus rapide.
- Le filigrane et le clonage de voix.
- Le modèle de transcription et les réglages de fin de tour.

---

## État au 2026-12-10 (fin de la session 1)

Les trois parties sont codées sur la branche `modele-tts` (trois commits), relues une à une. 338 tests
passent (306 au départ ; `tests/test_voix.py` en ajoute 32). Rien n'a été lancé contre le vrai AssemblyAI :
ni Joi, ni la commande de comparaison.

Vérifié pendant la session (documentation d'AssemblyAI, pages `create-speech` et `select-the-model`) :
- `model_id` est un champ du corps de `POST /v1/speech`, en minuscules (`assemblyai-tts-1`,
  `assemblyai-tts-1-1`). Sans lui, c'est `assemblyai-tts-1-1` dans toutes les langues.
- Chaque réponse 200 nomme le modèle dans l'en-tête `X-TTS-Model` : c'est ce que le monitoring montre.
- Une voix pas prête sur le modèle demandé donne un 422 `voice_not_paired` ; un modèle inconnu, un 422
  `model_not_found`. Le corps d'une erreur est du JSON avec `code` et `message`.
- Pas vérifié : sur quels modèles une voix créée est prête par défaut (page `cloned-voices`, non lue).

Écarts au plan :
- **Le coût de la comparaison était faux dans ce plan** (« une fraction de cent ») : les dix phrases font
  environ 800 caractères, soit à peu près un cent américain par modèle. L'aide et le README disent ce chiffre.
- Partie 2 : un refus est redit s'il change ou après une synthèse réussie, pas « une fois pour toutes ».
  408 et 429 restent des pannes passagères (avertissement), pas des refus. Le « Dernier refus » du
  monitoring porte sa date et n'est en alerte que tant que Joi parle par le repli.
- Partie 2 : le message ne dit pas que le réglage est faux (un 4xx peut venir d'une seule phrase), il
  dit de vérifier `JOI_MODELE_TTS` et `JOI_VOIX_ASSEMBLYAI` si ça se répète.
- Partie 3 : le temps de chaque phrase va dans un `phrases.txt` par modèle (avec le texte), l'écran ne
  montre que la médiane. Les essais d'avant d'un modèle ne sont effacés qu'après sa première phrase réussie.
- `tests/test_voix.py` est né à la partie 1 (pour ses propres tests), et non à la partie 2.

Restent à l'utilisateur :
- voir dans le tableau de bord d'AssemblyAI si la voix de Joi est prête sur `assemblyai-tts-1-1` ;
- lancer `.venv\Scripts\python -m joi.voix comparer assemblyai-tts-1 assemblyai-tts-1-1`, écouter
  `donnees/essais-voix/`, choisir ;
- mettre `JOI_MODELE_TTS` dans `.env`, puis regarder « Dernier moteur » et « Dernier refus » (Alt+M) à la
  première conversation ; effacer les anciens fichiers de `donnees/voix/` et `donnees/essais-voix/` s'il
  le veut.

Reste à coder : rien dans ce plan. Piste notée par la relecture : avec `JOI_MODELE_TTS` vide, le cache ne
suit pas un changement du modèle par défaut d'AssemblyAI (l'en-tête `X-TTS-Model` permettrait de le voir).
