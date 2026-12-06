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
| Game-end overlay | `"再来一次"`, `"晒一晒"`, `"继续"`, `"你超时了！"` | Tap `"继续"` |
| Post-game popups | `"我可以！"`, `"耶！...真棒！"`, `"领取"`, `"跳过"`, `"不用了"` | Tap progression button (avoid `"复盘对局"`, `"晒一晒"`, `"去分享"`) |

## 4. Pawn Promotion Handling

- When Stockfish outputs a 5-character UCI move (e.g., `e7e8q`), move the pawn with a double-tap first (`e7` → `e8`).
- Observe briefly (`wait_ms: 350`, `ocr: true`):
  - If Duolingo exposes an accessibility button for the piece (`后`/`Queen`, `车`/`Rook`, `象`/`Bishop`, `马`/`Knight`), tap by `ref`.
  - Otherwise tap the vertical promotion column slot calculated by `BoardGeometry.promotion_choice_screen_xy` (Queen at promotion square, Rook 1 square inward, Bishop 2 inward, Knight 3 inward).
- When the **opponent** promotes, occupancy alone matches `q/r/b/n` equally; `GameTracker` defaults to Queen (`q`) and automatically retries `n/r/b` on the next ply if a mismatch occurs.

## 5. Calibration & Non-Standard Screens

To inspect board calibration on any saved screenshot:

```bash
python3 scripts/chess_engine.py calibrate /path/to/board.jpg --screen-w 1170 --screen-h 2532
```

If an Android aspect ratio or notch shifts the board unexpectedly, pass `--board-y0 <pixels>` to `auto_play.py` or `chess_engine.py` to lock the exact top edge of the board in screen pixels.
