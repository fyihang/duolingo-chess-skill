# Duolingo Chess Skill & Standalone Auto-Player

**English** | [简体中文](./README.zh-CN.md) | [Français](./README.fr.md)

A **2-in-1 standalone terminal runner + reusable Agent Skill** for automating Duolingo Chess matches and Daily Puzzles using **[Pinky](https://github.com/DIYgod/pinky) MCP**, local pixel & piece-silhouette board recognition, and a persistent **Stockfish** UCI engine.

> **Environment & Prerequisite**
> - **Built & tested on Mac + iPhone** (macOS host running Pinky + Stockfish, connected to a real iPhone running Duolingo iOS).
> - **Prerequisite application**: Requires **[Pinky](https://github.com/DIYgod/pinky)** (`Pinky.app`) installed and paired with your phone. Pinky provides the local MCP server and real-time supervision (you can watch every move and stop or take over at any time).
> - **Recommended runtime**: Running this skill inside an Agent Harness such as **Antigravity** (or other Agent Skills-compatible harnesses) is strongly recommended. Normal moves still run at full speed via the local zero-token script, while the harness provides strong **self-healing & fallback recovery**—visually inspecting screenshots, dismissing novel Duolingo popups, repairing `AMBIGUOUS` states, or patching selectors/templates on the fly when unexpected UI changes occur.
> - **Not auto-installed**: `SKILL.md` and its scripts stay inside this repository by default and do not modify `~/.agents/skills` or `~/.gemini`. Run `./install-skill.sh` whenever you want to register it as a global Agent Skill.

---

## Architecture

```text
duolingo-chess-skill/
├── SKILL.md                   # Agent Skill entrypoint (Agent Skills / Antigravity spec)
├── references/
│   └── sop.md                 # UI state machine, Agent fallback templates, Daily Puzzle, promotion & recovery SOP
├── scripts/
│   ├── chess_engine.py        # Dynamic calibration, dark/light vision, 16×16 FEN recognition, self-healing recovery, Stockfish + ponder
│   ├── pinky_mcp.py           # Zero-dependency stdio JSON-RPC 2.0 client for Pinky MCP (elements, OCR, toasts, images)
│   └── auto_play.py           # Standalone autonomous runner (random/Oscar matches, Daily Puzzles, mid-game takeover, cooldown guard)
├── tests/                     # Unit tests (synthetic boards, FEN recognition, mock MCP server, UI state machine)
└── install-skill.sh           # Optional installer (symlink or copy to ~/.agents/skills/duolingo-chess)
```

### Key Highlights

- **Standalone & Zero-Token Execution**: `scripts/auto_play.py` talks directly to local Pinky MCP over stdio JSON-RPC with no LLM round-trip latency (~1–2s per move), eliminating Duolingo's 20-second move-1 timeout risk when playing Black.
- **Persistent Stockfish + Background Pondering**: Keeps a single Stockfish UCI process alive across moves and precomputes responses to the predicted opponent reply while the opponent thinks (0 ms cache hits).
- **Dynamic Board Calibration**: Auto-detects the 8×8 checkerboard geometry across portrait screen resolutions, dark/light themes, and both standard match (`y0≈832`) and low-contrast Daily Puzzle (`y0≈930`) layouts (with `--board-y0` manual override if needed).
- **Daily Puzzle & Chained Lesson Solver (`--mode puzzle`, Any Position & Move Count)**: Recognizes arbitrary puzzle FENs locally via resolution- and theme-invariant 16×16 exterior-BFS piece silhouettes (`P, N, B, R, Q, K`), auto-learns exact phone/theme templates from `startpos` (or via `learn_templates`), validates White/Black orientation legality (with promotion-rank heuristics and automatic orientation-flip recovery if Move 1 fails to register), solves any mate-in-N or tactical material-winning line with Stockfish, loops dynamically via `GameTracker.step()` until completion, and supports chaining multiple consecutive puzzles (e.g. chess lessons) with `--games N`.
- **Self-Healing Desync Recovery & Mid-Game Resume**: If an animation slip or dropped frame triggers `AMBIGUOUS`, `GameTracker.recover_from_board()` automatically rewinds 1–4 recent plies or falls back to full visual FEN re-sync so matches continue without aborting. Also supports taking over live games via `--mode current` (optionally with `--init-moves`).
- **Hybrid Zero-Drop Gestures**: Uses fast `phone_drag` for single-square moves (8 surrounding squares), knight jumps (`1×2` / `2×1`, which have no legal intermediate drop squares), and initial 2-square pawn pushes; automatically switches to reliable `phone_batch` double-tap for multi-square slides (Q/R/B), castling, promotions, and retries.
- **Verified Horizontal Promotion & UI Resilience**: Resolves Duolingo's in-board horizontal `"兵升变"` / `"Promote"` popover (`Q, R, B, N` left-to-right via 3-layer fallback: in-board accessibility button → board-bounded OCR header anchor with `< 1 px` calibrated offsets → clamped geometry, supporting both Queen and underpromotions, with post-tap dismissal verification and retry while ignoring lesson prompts above the board). Also handles post-game / post-puzzle popups (avoiding share/review buttons and static praise headings), parses `toast:` messages, retries lobby start taps via coordinates on partial diffs, detects matchmaking cooldowns, and guarantees `phone_release` on exit or `Ctrl+C`.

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

# Enter and solve today's Daily Puzzle (or chain up to N consecutive puzzles/lessons)
python3 scripts/auto_play.py --mode puzzle
python3 scripts/auto_play.py --mode puzzle --games 5

# Replay an already-solved Daily Puzzle, or pass a manually verified FEN / side override
python3 scripts/auto_play.py --mode puzzle --replay-puzzle
python3 scripts/auto_play.py --mode puzzle --fen "<FEN>" --color w

# Attach to a match already open on your iPhone (optionally seed known UCI moves or --dry-run)
python3 scripts/auto_play.py --mode current --dry-run
python3 scripts/auto_play.py --mode current --init-moves "e2e4 e7e5 g1f3"

# Inspect all CLI flags
python3 scripts/auto_play.py --help
```

### Engine & Vision CLI Utilities (`scripts/chess_engine.py`)

Useful for calibration, Agent-driven fallback, or caching exact piece templates for your phone/theme:

```bash
python3 scripts/chess_engine.py calibrate /path/to/board.jpg --screen-w 1170 --screen-h 2532
python3 scripts/chess_engine.py learn_templates /path/to/startpos.jpg
python3 scripts/chess_engine.py recognize /path/to/puzzle.jpg
python3 scripts/chess_engine.py sync_puzzle /path/to/puzzle.jpg 500
```

> On the first run of the standalone client, Pinky shows an approval card on macOS. Approve it once in Pinky and the script resumes automatically. Press `Ctrl+C` or click **Stop** in Pinky at any time to cleanly release your iPhone.

---

## Usage 2: Install as a Reusable Agent Skill (Recommended with Antigravity)

Running through an Agent Harness like **Antigravity** combines the speed of the standalone runner with full visual self-repair whenever Duolingo introduces new event modals, unexpected dialogs, or recognition edge cases. To invoke this workflow from any new Agent conversation (e.g. *"Win 2 random Duolingo Chess matches on my iPhone"* or *"Solve today's Duolingo Daily Chess Puzzle"*), install the skill once:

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

All 22 unit tests run locally using Python stdlib `unittest`, Pillow, and Stockfish (without touching your iPhone):

```bash
python3 -m unittest discover -s tests -v
```

---

## Disclaimer

This project and Agent Skill are provided for educational and personal automation purposes only. Any use of this tool is solely the responsibility of the user and is not affiliated with or the responsibility of the developer. It is intended only to help players quickly bring their Duolingo Chess Elo rating in line with their actual playing strength, **not** for cheating or gaining an unfair advantage. Users are responsible for complying with Duolingo's Terms of Service and applicable rules.

---

## License

[MIT](./LICENSE)
