# Duolingo Chess Skill & Standalone Auto-Player

**English** | [简体中文](./README.zh-CN.md) | [Français](./README.fr.md)

A **2-in-1 standalone terminal runner + reusable Agent Skill** for automating Duolingo Chess using **[Pinky](https://github.com/DIYgod/pinky) MCP**, local pixel-based board recognition, and a persistent **Stockfish** UCI engine.

> **Environment & Prerequisite**
> - **Built & tested on Mac + iPhone** (macOS host running Pinky + Stockfish, connected to a real iPhone running Duolingo iOS).
> - **Prerequisite application**: Requires **[Pinky](https://github.com/DIYgod/pinky)** (`Pinky.app`) installed and paired with your phone. Pinky provides the local MCP server and real-time supervision (you can watch every move and stop or take over at any time).
> - **Not auto-installed**: `SKILL.md` and its scripts stay inside this repository by default and do not modify `~/.agents/skills` or `~/.gemini`. Run `./install-skill.sh` whenever you want to register it as a global Agent Skill.

---

## Architecture

```text
duolingo-chess-skill/
├── SKILL.md                   # Agent Skill entrypoint (Agent Skills / Antigravity spec)
├── references/
│   └── sop.md                 # UI state machine, Agent fallback templates, promotion & recovery SOP
├── scripts/
│   ├── chess_engine.py        # Dynamic board calibration, dark/light vision, persistent Stockfish + pondering
│   ├── pinky_mcp.py           # Zero-dependency stdio JSON-RPC 2.0 client for Pinky MCP
│   └── auto_play.py           # Standalone autonomous runner (lobby, multi-game, cooldown guard, hybrid moves)
├── tests/                     # Unit tests (synthetic boards, mock MCP server, UI state machine)
└── install-skill.sh           # Optional installer (symlink or copy to ~/.agents/skills/duolingo-chess)
```

### Key Highlights

- **Standalone & Zero-Token Execution**: `scripts/auto_play.py` speaks directly to local Pinky MCP over stdio JSON-RPC with no LLM round-trip latency (~1–2s per move), eliminating Duolingo's 20-second move-1 timeout risk when playing Black.
- **Persistent Stockfish + Background Pondering**: Keeps a single Stockfish UCI process alive across moves and precomputes responses to the predicted opponent reply while the opponent thinks (0 ms cache hits).
- **Dynamic Board Calibration**: Auto-detects the 8×8 checkerboard geometry across portrait screen resolutions and dark/light themes (with `--board-y0` manual override if needed).
- **Hybrid Zero-Drop Gestures**: Uses fast `phone_drag` for single-square moves and initial 2-square pawn pushes, and automatically switches to reliable `phone_batch` double-tap for multi-square slides, knight jumps, castling, promotions, and retries.
- **Safety & Recovery**: Handles pawn promotion pickers, post-game victory/leaderboard/reward popups, `RETRY_LAST` unregistered-move retries, matchmaking cooldown detection, and guaranteed `phone_release` on exit or `Ctrl+C`.

---

## Prerequisites (Mac + iPhone)

1. **Mac + iPhone with [Pinky](https://github.com/DIYgod/pinky)**:
   - Install and open `Pinky.app` on your Mac (default binary path: `/Applications/Pinky.app/Contents/MacOS/Pinky`) and connect your unlocked iPhone via USB or Wi-Fi.
2. **Stockfish**:
   ```bash
   brew install stockfish
   ```
3. **Python 3.10+ with Pillow** (no other third-party Python packages required):
   ```bash
   python3 -c "import PIL; print(PIL.__version__)"
   ```

---

## Usage 1: Standalone Terminal Runner (Fastest, Zero Tokens)

```bash
# Play 3 ranked matches against random opponents (hybrid gestures + pondering + 150ms/move)
python3 scripts/auto_play.py --games 3 --mode random

# Rank-up mode: keep playing until reaching 2 wins
python3 scripts/auto_play.py --wins 2 --mode random --movetime 150

# Play against Oscar AI with optional human-like pacing and adjustable strength
python3 scripts/auto_play.py --games 1 --mode oscar --skill-level 15 --human-delay 0.5,1.5

# Attach to a match already open on your iPhone (--dry-run observes and calculates without tapping)
python3 scripts/auto_play.py --mode current --dry-run

# Inspect all CLI flags
python3 scripts/auto_play.py --help
```

> On the first run of the standalone client, Pinky shows an approval card on macOS. Approve it once in Pinky and the script resumes automatically. Press `Ctrl+C` or click **Stop** in Pinky at any time to cleanly release your iPhone.

---

## Usage 2: Install as a Reusable Agent Skill

To invoke this workflow from any new Agent conversation (e.g. *"Win 2 random Duolingo Chess matches on my iPhone"*), install the skill once:

```bash
# Symlink into ~/.agents/skills/duolingo-chess (default, cross-runtime; stays in sync with git)
./install-skill.sh

# Or install to Antigravity's ~/.gemini/config/skills/duolingo-chess directory
./install-skill.sh --target ~/.gemini/config/skills/duolingo-chess

# Or copy files instead of symlinking
./install-skill.sh --copy
```

---

## Running Tests

All unit tests run locally using Python stdlib `unittest`, Pillow, and Stockfish (without touching your iPhone):

```bash
python3 -m unittest discover -s tests -v
```

---

## Disclaimer

This project and Agent Skill are provided for educational and personal automation purposes only. Any use of this tool is solely the responsibility of the user and is not affiliated with or the responsibility of the developer. It is intended only to help players quickly bring their Duolingo Chess Elo rating in line with their actual playing strength, **not** for cheating or gaining an unfair advantage. Users are responsible for complying with Duolingo's Terms of Service and applicable rules.

---

## License

[MIT](./LICENSE)
