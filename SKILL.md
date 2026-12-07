---
name: duolingo-chess
description: Use when playing Duolingo Chess on a connected phone via Pinky MCP, automating ranked random/Oscar matches or Daily Puzzles, diagnosing board recognition or move-1 timeout issues, or resuming interrupted Duolingo Chess games.
---

# Duolingo Chess Automation

## Overview

Combine local pixel-based board recognition and a persistent Stockfish UCI engine with Pinky MCP phone control. Prefer the standalone zero-token runner (`scripts/auto_play.py`) for normal matches, and fall back to step-by-step Agent control (`scripts/chess_engine.py` + Pinky MCP tools) only when unexpected UI popups or `AMBIGUOUS` board states require visual intervention.

## Prerequisites

- **Pinky.app** running on macOS with an unlocked phone connected (`/Applications/Pinky.app/Contents/MacOS/Pinky mcp`).
- **Stockfish** installed locally (`brew install stockfish`).
- **Python 3.10+** with **Pillow** (`PIL`).

## Mode Selection

| Situation | Mode | Command / Entry |
| --- | --- | --- |
| Play 1+ random or Oscar matches automatically | **Standalone runner (default)** | `python3 scripts/auto_play.py --games 3 --mode random` |
| Grind until N wins (rank promotion) | **Standalone runner** | `python3 scripts/auto_play.py --wins 2 --mode random` |
| Solve today's Daily Puzzle (arbitrary move count) | **Standalone runner** | `python3 scripts/auto_play.py --mode puzzle` |
| Take over a match already open on screen | **Standalone runner** | `python3 scripts/auto_play.py --mode current` |
| Novel UI modal, 宝箱/活动弹窗, or `AMBIGUOUS` recovery | **Agent-driven fallback** | See [references/sop.md](./references/sop.md) |

Run `python3 scripts/auto_play.py --help` and `python3 scripts/chess_engine.py --help` for full flags.

## Critical Operating Rules

1. **Exclusive phone lease (`lease_held`)**: Pinky allows only ONE active session per phone. If the Agent currently holds a lease via `phone_connect`, call `phone_release` **before** launching `scripts/auto_play.py`.
2. **Never fight matchmaking cooldowns**: If Duolingo shows `"你弃局太多了，请稍等"` / `"还剩 MM:SS"`, tap `"取消"` and stop (or wait out the cooldown). Do not repeatedly re-queue.
3. **Hybrid gesture discipline (Agent fallback)**:
   - Single-square moves (8 surrounding squares), knight jumps (`1×2` / `2×1`), and initial 2-square pawn pushes: `phone_drag` (`duration_ms: 150, hold_ms: 0, pause_ms: 50, settle_ms: 150`).
   - Multi-square slides (Q/R/B), castling, promotions, and retries: `phone_batch` double-tap (`tap from_sq settle_ms: 0` → `tap to_sq settle_ms: 150`) to prevent mid-drag piece drops on iOS.
4. **Move-1 20-second timeout protection (Agent fallback)**: In Agent-driven random matches, bundle match start + `wait_for("退出")` + blind `1. e4` / fallback `1... e6` into a single `phone_batch` (template in [references/sop.md](./references/sop.md)). The standalone runner has <2s move latency and needs no blind compromise.
5. **Always release the phone**: Ensure `phone_release` runs on completion, cooldown, error, or user stop.

## Common Mistakes

| Mistake | Fix |
| --- | --- |
| Running `auto_play.py` while Agent still holds `phone_connect` | Call `phone_release` first; otherwise `auto_play.py` fails with `lease_held`. |
| Fast long-distance `phone_drag` (`duration_ms: 120` across 5+ squares) | Drops pieces mid-board on iOS. Use `phone_batch` double-tap for long moves. |
| Observing then thinking via LLM on Black's move 1 | Exceeds Duolingo's 20s move-1 clock and triggers 15m/60m cooldown. Use `auto_play.py` or the batched `1... e6` SOP. |
| Hardcoding `1170x2532` pixel coordinates or puzzle move counts | Let `chess_engine.py` auto-calibrate board geometry (`calibrate` / `sync1` / `sync_puzzle`) and loop dynamically with `step` until `PUZZLE_SOLVED` (never assume 3 moves). |

## References

- Detailed UI state machine, Agent fallback templates, promotion handling, and troubleshooting: [references/sop.md](./references/sop.md)
