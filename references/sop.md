# Duolingo Chess SOP & Troubleshooting Reference

Detailed procedures for Agent-driven fallback, UI state handling, promotion resolution, and recovery when `scripts/auto_play.py` pauses or hands off.

## 1. Standalone Runner Handoff Protocol

When running inside an AI Agent conversation:

1. Check whether the conversation currently holds a Pinky lease; if so, call `phone_release` first.
2. Launch the standalone script from the skill root:
   ```bash
   python3 scripts/auto_play.py --games 3 --mode random --movetime 150
   ```
3. On the **first run** of a standalone client, Pinky displays an approval prompt on macOS. Tell the user to approve it in Pinky; the script automatically retries with `approval_id` until approved.
4. If the script exits with:
   - `outcome=cooldown`: Report the remaining cooldown time to the user and stop. Optionally offer `/schedule` or `--wait-cooldown`.
   - `outcome=ambiguous`: Connect with `phone_connect`, take a visual `phone_observe(screenshot=True)` to inspect the board or popup, resolve the UI/state manually, then resume or finish the game.

## 2. Agent-Driven Fallback Workflow

Use this workflow only when you must play turn-by-turn directly through the Agent's `phone_*` MCP tools (e.g., debugging a new Duolingo UI screen or recovering an `AMBIGUOUS` game).

### Step A: Start Match with Zero-Timeout Move-1 Batch

Because LLM round-trips take 6–15s per turn, Duolingo's 20-second move-1 clock can expire when playing Black if you wait for `phone_observe` + script + LLM reply. Pack match start and move-1 protection into one `phone_batch`:

- Coordinates below are for `1170×2532` (scale linearly by `screen_w / 1170` and `screen_h / 2532` on other phones, or query `python3 scripts/chess_engine.py calibrate <img.jpg>` first):
  - White `e2 -> e4` (`(658, 1782) -> (658, 1490)` — also corresponds to Black `d7 -> d5` if flipped)
  - Black universal legal `e7 -> e6` (`(511, 1782) -> (511, 1636)` — legal against all 20 White first moves)

```json
{
  "intent": "Start match and guard against move-1 timeout",
  "steps": [
    { "tool": "tap", "find": "开始对局" },
    { "tool": "wait_for", "text": "退出", "timeout_ms": 25000 },
    { "tool": "drag", "from": {"x": 658, "y": 1782}, "to": {"x": 658, "y": 1490}, "duration_ms": 150, "hold_ms": 0, "pause_ms": 50, "settle_ms": 3000 },
    { "tool": "drag", "from": {"x": 511, "y": 1782}, "to": {"x": 511, "y": 1636}, "duration_ms": 150, "hold_ms": 0, "pause_ms": 50, "settle_ms": 2000 },
    { "tool": "drag", "from": {"x": 511, "y": 1782}, "to": {"x": 511, "y": 1636}, "duration_ms": 150, "hold_ms": 0, "pause_ms": 50, "settle_ms": 150 }
  ]
}
```

Then observe once with `screenshot: true` and synchronize the engine:

```bash
python3 scripts/chess_engine.py sync1 /path/to/screenshot.jpg 150
```

### Step B: Per-Move Loop

1. `phone_observe(screenshot=True, wait_ms=1500)`
2. Run:
   ```bash
   python3 scripts/chess_engine.py step /path/to/screenshot.jpg 150
   ```
3. Act on `STATUS=...`:
   - `STATUS=OK`: Execute `FROM -> TO` using `GESTURE=drag` (`phone_drag`) or `GESTURE=tap` (`phone_batch` with two taps: `settle_ms: 0` then `settle_ms: 150`). If `PROMO=...` is present, tap the promotion piece button (or the printed `PROMO` coordinate).
   - `STATUS=WAIT`: Opponent has not moved yet; observe again.
   - `STATUS=RETRY_LAST`: Previous move did not register; replay `FROM -> TO` via `phone_batch` double-tap.
   - `STATUS=GAME_OVER`: No legal moves remain; wait for the end overlay.
   - `STATUS=AMBIGUOUS`: Visually inspect the screenshot! If a move was dropped on the wrong square or a piece drifted, fix state with:
     ```bash
     python3 scripts/chess_engine.py undo 1
     # or reset full move list:
     python3 scripts/chess_engine.py new w e2e4 e7e5 ...
     python3 scripts/chess_engine.py play 150
     ```

## 3. Verified Duolingo UI Signals (ZH & EN)

| Screen | Reliable Signals | Safe Action |
| --- | --- | --- |
| Other Duolingo tab | `button "国际象棋对局"` / `"Chess"` | Tap tab |
| Chess lobby | `"开启对局"`, `"挑战随机对手"`, `"挑战奥斯卡"`, `"开始对局"` | Select mode, tap `"开始对局"` |
| Matchmaking | `"正在为你匹配完美对手"` + `button "取消"` | Wait for `"退出"` |
| Cooldown | `"你弃局太多了，请稍等"` + `"还剩 MM:SS"` | Tap `"取消"`, report remaining time |
| Active board | `button "退出"` without `"继续"` / `"再来一次"` | Play moves |
| Daily Puzzle home | `"多儿每日谜题"` / `"Daily Puzzle"` + `"破解谜题"` (or `"重来"` if solved) | Tap `"破解谜题"` (`--replay-puzzle` to tap `"重来"`) |
| Daily Puzzle active | `button "退出"` + `"步内破解"` / `"谜题时间"` / `"Puzzle"` / `"Mate in"` | Run `sync_puzzle` + loop `step` until solved (any move count) |
| Daily Puzzle solved | `"完美破解"` / `"轻松碾压"` / `"完美解决"` / `"分享战绩"` | Tap `"轻松碾压！"` → `"继续"` (avoid `"分享战绩"`, `"去分享"`) |
| Game-end overlay | `"再来一次"`, `"晒一晒"`, `"继续"`, `"你超时了！"` | Tap `"继续"` |
| Post-game popups | `"我可以！"`, `"耶！...真棒！"`, `"领取"`, `"跳过"`, `"不用了"` | Tap progression button (avoid `"复盘对局"`, `"晒一晒"`, `"去分享"`, `"分享战绩"`) |

## 3.5 Daily Puzzle Workflow (Arbitrary Positions & Move Counts)

Unlike standard matches starting from `startpos`, Duolingo Daily Puzzles start from arbitrary middlegame/endgame positions and vary in move count (1-move, 2-move, 3-move, 4+ move mates or non-mate tactical wins):

1. **Standalone (recommended)**:
   ```bash
   python3 scripts/auto_play.py --mode puzzle
   # Replay an already-solved puzzle or supply a visually verified FEN if needed:
   python3 scripts/auto_play.py --mode puzzle --replay-puzzle
   python3 scripts/auto_play.py --mode puzzle --fen "<FEN>"
   ```
2. **Agent fallback**:
   - Capture the puzzle board with `phone_observe(screenshot=True)` and run:
     ```bash
     python3 scripts/chess_engine.py --screen-w 1170 --screen-h 2532 sync_puzzle /path/to/board.jpg 500
     ```
   - `sync_puzzle` auto-calibrates the puzzle board (typically `y0 ≈ 930` on `1170×2532` due to Duo's speech bubble), recognizes all 6 piece silhouettes (`P, N, B, R, Q, K`), infers orientation (`w` vs `b`) with king-in-check legality validation, solves with Stockfish, and saves `start_fen` to state.
   - If piece recognition reports `STATUS=AMBIGUOUS` (e.g. a novel custom piece theme), inspect the screenshot visually and pass `--fen "<FEN>"` to `sync_puzzle` (or run `chess_engine.py new_fen "<FEN>"` + `play 500`).
   - Execute move 1 using the printed `GESTURE`, then reuse the normal `chess_engine.py step /path/to/next.jpg 500` loop until Duolingo shows `"完美破解"` / `"轻松碾压！"` — never hardcode the move count.
   - Optional: run `chess_engine.py learn_templates /path/to/startpos.jpg` once (also learned automatically on first match startpos) to cache phone- and theme-exact 16×16 piece silhouettes in `~/.cache/duolingo-chess/piece_templates.json`.

## 4. Pawn Promotion Handling

- When Stockfish outputs a 5-character UCI move (e.g., `e7e8q` or underpromotion `c7c8n`), move the pawn with a double-tap first (`e7` → `e8`, `settle_ms: 350`).
- Observe with `ocr: true` (up to 2 attempts, `wait_ms: 450` / `600`) and look strictly **inside the vertical board band** for the popover:
  - Layer 1: If Duolingo exposes an in-board accessibility button (`后`/`Queen`, `车`/`Rook`, `象`/`Bishop`, `马`/`Knight`), tap by `ref`.
  - Layer 2 (default on Duolingo iOS): Anchor on the in-board OCR title `"兵升变"` / `"Promote"` (`len <= 12`, `board_y0 <= y <= board_y0 + board_size`, so lesson prompts above the board like `"先捉双，再升变。"` never false-trigger). Four icons sit left-to-right below the title at `ty + 0.92 * sq` with horizontal offsets **`-1.33, -0.38, +0.54, +1.50 * sq`** for **Q, R, B, N** (verified `< 1 px` error across left, center, and right edge files `c8`/`e8`/`h8`).
  - Layer 3: Geometric fallback via `BoardGeometry.promotion_choice_screen_xy` (horizontal card clamp margin `2.28 * sq`, icon row `y0 + 2.51 * sq`).
- After tapping the piece icon, verify via `observe(ocr=True, wait_ms=350)` that the `"兵升变"` popover dismissed, and retry once if it remained open.
- When the **opponent** promotes, occupancy alone matches `q/r/b/n` equally; `GameTracker` defaults to Queen (`q`) and automatically retries `n/r/b` on the next ply if a mismatch occurs.

## 5. Calibration & Non-Standard Screens

To inspect board calibration on any saved screenshot:

```bash
python3 scripts/chess_engine.py calibrate /path/to/board.jpg --screen-w 1170 --screen-h 2532
```

If an Android aspect ratio or notch shifts the board unexpectedly, pass `--board-y0 <pixels>` to `auto_play.py` or `chess_engine.py` to lock the exact top edge of the board in screen pixels.
