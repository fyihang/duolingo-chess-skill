# Duolingo Chess Skill & Joueur Automatique Autonome

[English](./README.md) | [简体中文](./README.zh-CN.md) | **Français**

Une solution **2-en-1** combinant un **script autonome en ligne de commande (zéro token LLM)** et un **Agent Skill réutilisable** pour automatiser les parties et énigmes du jour sur Duolingo Chess grâce à **[Pinky](https://github.com/DIYgod/pinky) MCP**, une reconnaissance locale par pixels et silhouettes de pièces, et un moteur **Stockfish** UCI persistant.

> **Environnement et prérequis**
> - **Conçu et testé sur Mac + iPhone** (hôte macOS exécutant Pinky et Stockfish, connecté à un véritable iPhone avec l'application Duolingo iOS).
> - **Application préalable requise** : nécessite **[Pinky](https://github.com/DIYgod/pinky)** (`Pinky.app`) installé et appairé avec votre téléphone. Pinky fournit le serveur MCP local et assure la supervision en temps réel (vous voyez chaque coup et pouvez interrompre ou reprendre la main à tout moment).
> - **Environnement d'exécution recommandé** : il est vivement conseillé d'utiliser ce projet au sein d'un *Agent Harness* tel qu'**Antigravity** (ou tout harness compatible Agent Skills). Les coups normaux restent exécutés à pleine vitesse par le script local sans tokens, tandis que le harness apporte une forte **capacité d'auto-réparation** en cas d'imprévu : inspection visuelle des captures, fermeture de nouvelles fenêtres Duolingo, reprise sur état `AMBIGUOUS` ou ajustement immédiat des sélecteurs et gabarits.
> - **Sans installation automatique** : `SKILL.md` et les scripts restent dans ce dépôt par défaut sans modifier `~/.agents/skills` ni `~/.gemini`. Exécutez `./install-skill.sh` lorsque vous souhaitez l'installer comme Skill global.

---

## Architecture

```text
duolingo-chess-skill/
├── SKILL.md                   # Point d'entrée de l'Agent Skill (spécification Agent Skills / Antigravity)
├── references/
│   └── sop.md                 # Machine à états UI, mode secours Agent, énigmes du jour, promotions et dépannage
├── scripts/
│   ├── chess_engine.py        # Calibration dynamique, vision clair/sombre, reconnaissance FEN 16×16, auto-réparation, Stockfish + ponder
│   ├── pinky_mcp.py           # Client stdio JSON-RPC 2.0 sans dépendance externe (éléments, OCR, toasts, captures)
│   └── auto_play.py           # Exécuteur autonome (parties classées/Oscar, énigmes du jour, reprise en cours, cooldown)
├── tests/                     # Tests unitaires (plateaux synthétiques, reconnaissance FEN, serveur MCP simulé, machine à états UI)
└── install-skill.sh           # Script d'installation optionnel (lien symbolique ou copie vers ~/.agents/skills/duolingo-chess)
```

### Points forts

- **Exécution autonome sans consommer de tokens** : `scripts/auto_play.py` communique directement avec Pinky MCP via stdio JSON-RPC sans latence LLM (~1 à 2 s par coup), supprimant le risque de dépassement du chrono de 20 s au premier coup avec les Noirs.
- **Stockfish persistant + réflexion en arrière-plan (Ponder)** : conserve un unique processus Stockfish actif et précalcule la réponse au coup attendu pendant que l'adversaire réfléchit (réponse instantanée en 0 ms en cas de correspondance).
- **Calibration dynamique du plateau** : détecte automatiquement la grille 8×8 sur différentes résolutions en mode portrait, en thèmes clair et sombre, aussi bien en partie classique (`y0≈832`) que sur le plateau clair à faible contraste des énigmes du jour (`y0≈930`), avec option manuelle `--board-y0`.
- **Résolution d'énigmes du jour et séries de leçons (`--mode puzzle`, toute position et tout nombre de coups)** : identifie localement n'importe quelle position FEN grâce aux silhouettes 16×16 par BFS extérieur (`P, N, B, R, Q, K`), apprend automatiquement les gabarits exacts de l'appareil depuis `startpos` (ou via `learn_templates`, avec option `--fen`/`--color`), valide l'orientation légale Blancs/Noirs (avec heuristique de rangée de promotion et retournement automatique d'orientation si le 1er coup est rejeté), résout les mats en N coups comme les gains tactiques avec Stockfish, boucle dynamiquement via `GameTracker.step()` jusqu'à la fin et permet d'enchaîner plusieurs énigmes consécutives (leçons) avec `--games N`.
- **Auto-réparation en cas de désynchronisation et reprise en cours de partie** : en cas d'image transitoire ou d'état `AMBIGUOUS`, `GameTracker.recover_from_board()` rembobine automatiquement 1 à 4 demi-coups ou resynchronise le FEN complet par vision afin de poursuivre sans interrompre la partie. Permet aussi de reprendre une partie en cours avec `--mode current` (et `--init-moves` en option).
- **Stratégie de gestes hybride (zéro pièce lâchée)** : glisser-déposer rapide (`phone_drag`) pour les déplacements d'une case (8 cases adjacentes), les sauts de cavalier (`1×2` / `2×1`, sans case intermédiaire légale) et les poussées initiales de pion de 2 cases ; double-tap fiable (`phone_batch`) pour les longs trajets (D/T/F), roques, promotions et reprises.
- **Promotion horizontale vérifiée et robustesse UI** : résout la fenêtre horizontale de promotion `"兵升变"` / `"Promote"` à l'intérieur du plateau (`Q, R, B, N` de gauche à droite en 3 niveaux : bouton d'accessibilité → ancrage OCR borné au plateau avec précision `< 1 px` → géométrie bornée, compatible dame et sous-promotions, avec vérification de fermeture et relance tout en ignorant les consignes de leçon au-dessus du plateau). Ferme aussi proprement les écrans de fin de partie / classement / énigme (en évitant partage, revue et titres statiques de félicitations), analyse les `toast:`, relance le démarrage de partie par coordonnées si besoin, détecte le *cooldown* et garantit `phone_release` à la sortie ou sur `Ctrl+C`.

---

## Prérequis (Mac + iPhone)

1. **Mac + iPhone avec [Pinky](https://github.com/DIYgod/pinky)** :
   - Installez et lancez `Pinky.app` sur votre Mac (chemin par défaut : `/Applications/Pinky.app/Contents/MacOS/Pinky`) et connectez votre iPhone déverrouillé par câble USB ou Wi-Fi.
2. **Stockfish** :
   ```bash
   brew install stockfish
   ```
3. **Python 3.10+ avec Pillow** (aucune autre dépendance Python tierce requise) :
   ```bash
   python3 -c "import PIL; print(PIL.__version__)"
   ```

---

## Utilisation 1 : Lancement autonome en terminal (le plus rapide, zéro token)

```bash
# Enchaîner 3 parties contre des adversaires aléatoires (gestes hybrides + ponder + 150 ms/coup)
python3 scripts/auto_play.py --games 3 --mode random

# Mode montée de ligue : jouer jusqu'à obtenir 2 victoires
python3 scripts/auto_play.py --wins 2 --mode random --movetime 150

# Affronter l'IA Oscar avec niveau ajustable et délai naturel optionnel
python3 scripts/auto_play.py --games 1 --mode oscar --skill-level 15 --human-delay 0.5,1.5

# Ouvrir et résoudre automatiquement l'énigme du jour (ou enchaîner N énigmes/leçons)
python3 scripts/auto_play.py --mode puzzle
python3 scripts/auto_play.py --mode puzzle --games 5

# Rejouer une énigme déjà résolue, ou fournir un FEN / camp vérifié manuellement
python3 scripts/auto_play.py --mode puzzle --replay-puzzle
python3 scripts/auto_play.py --mode puzzle --fen "<FEN>" --color w

# Reprendre une partie déjà en cours sur l'iPhone (--dry-run analyse sans cliquer, --init-moves amorce l'historique)
python3 scripts/auto_play.py --mode current --dry-run
python3 scripts/auto_play.py --mode current --init-moves "e2e4 e7e5 g1f3"

# Afficher toutes les options
python3 scripts/auto_play.py --help
```

### Outils CLI de vision et moteur (`scripts/chess_engine.py`)

Utiles pour calibrer un écran, intervenir en mode secours Agent ou mettre en cache les gabarits exacts de pièces :

```bash
python3 scripts/chess_engine.py calibrate /path/to/board.jpg --screen-w 1170 --screen-h 2532
python3 scripts/chess_engine.py learn_templates /path/to/startpos.jpg
python3 scripts/chess_engine.py recognize /path/to/puzzle.jpg
python3 scripts/chess_engine.py sync_puzzle /path/to/puzzle.jpg 500
```

> Lors du premier lancement du client autonome, Pinky affiche une demande d'approbation sur macOS. Validez-la une fois dans Pinky et le script poursuivra automatiquement. Utilisez `Ctrl+C` ou le bouton **Stop** de Pinky à tout moment pour libérer proprement l'iPhone.

---

## Utilisation 2 : Installation en tant qu'Agent Skill réutilisable (recommandé avec Antigravity)

L'exécution dans un *Agent Harness* comme **Antigravity** associe la rapidité du script autonome à une auto-réparation visuelle complète face aux évolutions d'interface, nouveaux popups ou cas limites de reconnaissance. Pour déclencher ce flux depuis n'importe quelle nouvelle conversation Agent (ex. *« Gagne deux parties aléatoires sur Duolingo Chess »* ou *« Résous l'énigme d'échecs du jour sur Duolingo »*), installez le Skill une seule fois :

```bash
# Lien symbolique vers ~/.agents/skills/duolingo-chess (par défaut, multi-environnements ; synchronisé avec git)
./install-skill.sh

# Ou installation dans ~/.gemini/config/skills/duolingo-chess
./install-skill.sh --target ~/.gemini/config/skills/duolingo-chess

# Ou copie des fichiers au lieu d'un lien symbolique
./install-skill.sh --copy
```

---

## Exécution des tests

Les 22 tests unitaires s'exécutent localement avec `unittest` (bibliothèque standard Python), Pillow et Stockfish, sans toucher à votre iPhone :

```bash
python3 -m unittest discover -s tests -v
```

---

## Avertissement (Disclaimer)

Ce projet et cet Agent Skill sont fournis uniquement à des fins éducatives et d'automatisation personnelle. Toute utilisation de cet outil relève de la seule responsabilité de l'utilisateur et n'engage en aucun cas le développeur. Ce projet vise uniquement à aider les joueurs à ajuster rapidement leur classement Elo afin qu'il corresponde à leur véritable niveau de jeu, **et non à tricher**. Il appartient à l'utilisateur de respecter les conditions d'utilisation de Duolingo et des plateformes concernées.

---

## Licence

[MIT](./LICENSE)
