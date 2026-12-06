#!/usr/bin/env python3
"""Standalone autonomous Duolingo Chess player via Pinky MCP + Stockfish.

Runs directly from the terminal with zero LLM tokens:
  python3 scripts/auto_play.py --games 3 --mode random
  python3 scripts/auto_play.py --wins 2 --mode random --movetime 150
  python3 scripts/auto_play.py --mode oscar --games 1
  python3 scripts/auto_play.py --mode current --dry-run
"""

from __future__ import annotations

import argparse
import json
import random
import re
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

# Ensure sibling imports work whether invoked as `python3 scripts/auto_play.py`
# or `python3 -m scripts.auto_play`.
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from chess_engine import (  # noqa: E402
    BoardGeometry,
    GameTracker,
    StepResult,
    StockfishEngine,
    calibrate_board,
)
from pinky_mcp import (  # noqa: E402
    ParsedScreen,
    PinkyMCPClient,
    PinkyMCPError,
    ToolResult,
    UIElement,
    strip_bidi,
)

DUOLINGO_BUNDLE_ID = "com.duolingo.DuolingoMobile"

# Multilingual (ZH + EN) UI keyword patterns verified against Duolingo iOS
EXIT_MATCH_LABELS = ("退出", "Resign", "Quit")
GAME_OVER_SIGNALS = (
    "再来一次",
    "晒一晒",
    "你超时了",
    "复盘对局",
    "太太太丝滑",
    "平局",
    "将杀",
    "认输",
    "胜利",
    "Rematch",
    "Checkmate",
    "Stalemate",
    "Timeout",
    "You won",
    "You lost",
    "Draw",
)
COOLDOWN_SIGNALS = ("你弃局太多了", "弃局太多", "too many games", "Please wait")
MATCHMAKING_SIGNALS = ("正在为你匹配", "匹配", "Finding", "Searching for")
LOBBY_SIGNALS = ("开启对局", "挑战随机对手", "挑战奥斯卡", "开始对局", "Start match", "Play Oscar")
CHESS_TAB_LABELS = ("国际象棋对局", "Chess")
MODE_LABELS = {
    "random": ("挑战随机对手", "Random opponent", "Random"),
    "oscar": ("挑战奥斯卡", "Oscar"),
}
START_MATCH_LABELS = ("开始对局", "Start match", "Play match")
CANCEL_LABELS = ("取消", "Cancel")

# Safe post-game progression buttons (explicitly excluding Share / Review / Rematch)
POST_GAME_BUTTON_PRIORITIES = (
    "继续",
    "我可以",
    "真棒",
    "领取",
    "好的",
    "下一步",
    "跳过",
    "不了",
    "不用了",
    "关闭",
    "Continue",
    "Claim",
    "Got it",
    "Awesome",
    "Next",
    "Skip",
    "No thanks",
    "Close",
)
POST_GAME_AVOID = ("复盘", "晒一晒", "去分享", "分享", "再来一次", "Review", "Share", "Rematch")

PROMO_LABEL_MAP = {
    "q": ("后", "皇后", "Queen"),
    "r": ("车", "城堡", "Rook"),
    "b": ("象", "主教", "Bishop"),
    "n": ("马", "骑士", "Knight"),
}

COOLDOWN_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})")


def detect_ui_state(screen: ParsedScreen) -> str:
    """Classify the current Duolingo screen into a coarse automation state."""
    if screen.contains_any(COOLDOWN_SIGNALS):
        return "COOLDOWN"

    has_exit = screen.find_element(EXIT_MATCH_LABELS, role="button") is not None
    has_game_over = screen.contains_any(GAME_OVER_SIGNALS)
    has_continue = screen.find_element(("继续", "Continue"), role="button") is not None

    if has_exit and not has_game_over and not has_continue:
        return "MATCH_ACTIVE"
    if has_game_over or (has_exit and has_continue):
        return "GAME_OVER_OVERLAY"
    if screen.contains_any(MATCHMAKING_SIGNALS):
        return "MATCHMAKING"
    if screen.contains_any(LOBBY_SIGNALS) and screen.find_element(START_MATCH_LABELS, role="button"):
        return "LOBBY"
    if select_post_game_button(screen) is not None:
        return "POST_GAME_DIALOG"
    if screen.find_element(CHESS_TAB_LABELS, role="button") is not None:
        return "DUOLINGO_OTHER_TAB"
    return "UNKNOWN"


def extract_cooldown_seconds(screen: ParsedScreen) -> Optional[int]:
    """Parse remaining matchmaking cooldown (MM:SS) from Duolingo screen text."""
    for text in screen.all_texts():
        if "还剩" in text or "left" in text.lower() or "wait" in text.lower():
            m = COOLDOWN_TIME_RE.search(text)
            if m:
                return int(m.group(1)) * 60 + int(m.group(2))
    # Fallback: scan full text near cooldown banner
    clean = strip_bidi(screen.raw_text)
    m = COOLDOWN_TIME_RE.search(clean)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    return None


def select_post_game_button(screen: ParsedScreen) -> Optional[UIElement]:
    """Pick the safest progression button on victory/XP/leaderboard popups."""
    for pat in POST_GAME_BUTTON_PRIORITIES:
        pl = pat.lower()
        for el in screen.elements:
            if el.role != "button" or el.disabled:
                continue
            label = el.clean_label
            if not label:
                continue
            if any(bad.lower() in label.lower() for bad in POST_GAME_AVOID):
                continue
            if pl in label.lower():
                return el
    return None


def infer_game_outcome(screen: ParsedScreen, last_score: str) -> str:
    text = strip_bidi(screen.raw_text)
    if any(k in text for k in ("你超时了", "Timeout", "You lost", "输")):
        return "loss"
    if any(k in text for k in ("平局", "Draw", "Stalemate")):
        return "draw"
    if any(k in text for k in ("太太太丝滑", "胜利", "将杀", "赢", "You won", "Checkmate")):
        return "win"
    if last_score.startswith("mate ") and not last_score.startswith("mate -"):
        return "win"
    if last_score.startswith("cp "):
        try:
            cp = int(last_score.split()[1])
            if cp >= 300:
                return "win"
            if cp <= -300:
                return "loss"
        except ValueError:
            pass
    return "finished"


@dataclass
class GameRecord:
    index: int
    color: str
    outcome: str
    plies: int
    moves: List[str] = field(default_factory=list)
    duration_sec: float = 0.0
    note: str = ""


class DuolingoAutoPlayer:
    def __init__(
        self,
        pinky: PinkyMCPClient,
        engine: StockfishEngine,
        *,
        mode: str = "random",
        movetime_ms: int = 150,
        move_mode: str = "hybrid",
        ponder: bool = True,
        human_delay: Tuple[float, float] = (0.0, 0.0),
        board_y0: Optional[float] = None,
        wait_cooldown: bool = False,
        dry_run: bool = False,
        save_dir: Optional[Path] = None,
        verbose: bool = False,
    ) -> None:
        self.pinky = pinky
        self.engine = engine
        self.mode = mode
        self.movetime_ms = movetime_ms
        self.move_mode = move_mode
        self.ponder = ponder
        self.human_delay = human_delay
        self.board_y0 = board_y0
        self.wait_cooldown = wait_cooldown
        self.dry_run = dry_run
        self.save_dir = save_dir
        self.verbose = verbose

        self.screen_w: Optional[int] = None
        self.screen_h: Optional[int] = None
        self.stop_requested = False
        self.records: List[GameRecord] = []

    def log(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        print(f"[{ts}] {msg}", flush=True)

    def _update_screen_size(self, screen: ParsedScreen) -> None:
        if screen.screen_w and screen.screen_h:
            self.screen_w = screen.screen_w
            self.screen_h = screen.screen_h

    def _maybe_save_debug(self, tag: str, tr: ToolResult) -> None:
        if not self.save_dir:
            return
        self.save_dir.mkdir(parents=True, exist_ok=True)
        stamp = int(time.time() * 1000)
        if tr.images:
            ext = "png" if "png" in tr.images[0][0] else "jpg"
            (self.save_dir / f"{stamp}_{tag}.{ext}").write_bytes(tr.images[0][1])
        (self.save_dir / f"{stamp}_{tag}.txt").write_text(tr.text, encoding="utf-8")

    def _apply_human_delay(self) -> None:
        lo, hi = self.human_delay
        if hi > 0 and hi >= lo:
            delay = random.uniform(max(0.0, lo), hi)
            if delay > 0.02:
                time.sleep(delay)

    def execute_move(self, res: StepResult, ply_label: str) -> ToolResult:
        """Execute a computed move on the phone using drag or double-tap (+ promotion)."""
        assert res.best_move and res.from_xy and res.to_xy
        bm = res.best_move
        intent = f"Play {ply_label} {bm} ({res.score or 'book'})"

        if self.dry_run:
            self.log(f"[DRY-RUN] Would {res.gesture} {bm} {res.from_xy} -> {res.to_xy}")
            return ToolResult(text="", images=[], is_error=False, raw={})

        self._apply_human_delay()

        if res.gesture == "drag":
            tr = self.pinky.drag(
                res.from_xy,
                res.to_xy,
                duration_ms=150,
                hold_ms=0,
                pause_ms=50,
                settle_ms=150,
                intent=intent,
            )
        else:
            tr = self.pinky.batch(
                [
                    {"tool": "tap", "x": res.from_xy[0], "y": res.from_xy[1], "settle_ms": 0},
                    {"tool": "tap", "x": res.to_xy[0], "y": res.to_xy[1], "settle_ms": 150},
                ],
                intent=intent,
            )

        # Handle pawn promotion selector if 5-char UCI move (e.g. e7e8q)
        if len(bm) == 5:
            promo_piece = bm[4].lower()
            obs = self.pinky.observe(ocr=True, wait_ms=350)
            screen = obs.parsed_screen()
            btn = screen.find_element(PROMO_LABEL_MAP.get(promo_piece, ("后", "Queen")), role="button")
            if btn is not None:
                self.log(f"Promotion picker button found: '{btn.clean_label}' @{btn.x},{btn.y}")
                tr = self.pinky.tap(ref=btn.ref, settle_ms=200, intent=f"Promote to {promo_piece.upper()}")
            elif res.promo_xy is not None:
                self.log(f"Tapping promotion coordinate for {promo_piece.upper()} at {res.promo_xy}")
                tr = self.pinky.tap(
                    x=res.promo_xy[0],
                    y=res.promo_xy[1],
                    settle_ms=200,
                    intent=f"Promote to {promo_piece.upper()}",
                )

        return tr

    def ensure_in_chess_lobby(self, max_steps: int = 12) -> ParsedScreen:
        """Launch Duolingo, dismiss popups, and navigate to the Chess match lobby."""
        tr = self.pinky.observe()
        screen = tr.parsed_screen()
        self._update_screen_size(screen)

        if screen.bundle_id and screen.bundle_id != DUOLINGO_BUNDLE_ID:
            self.log(f"Switching to Duolingo ({DUOLINGO_BUNDLE_ID})...")
            tr = self.pinky.launch(DUOLINGO_BUNDLE_ID, intent="Open Duolingo for Chess")
            screen = tr.parsed_screen()
            self._update_screen_size(screen)

        for _ in range(max_steps):
            if self.stop_requested:
                break
            state = detect_ui_state(screen)
            if state in ("LOBBY", "MATCH_ACTIVE"):
                return screen
            if state == "COOLDOWN":
                cancel = screen.find_element(CANCEL_LABELS, role="button")
                if cancel:
                    tr = self.pinky.tap(ref=cancel.ref, intent="Cancel cooldown screen")
                    screen = tr.parsed_screen()
                    continue
                return screen
            if state == "DUOLINGO_OTHER_TAB":
                tab = screen.find_element(CHESS_TAB_LABELS, role="button")
                if tab:
                    self.log("Navigating to Duolingo Chess tab...")
                    tr = self.pinky.tap(ref=tab.ref, intent="Open Duolingo Chess tab")
                    screen = tr.parsed_screen()
                    self._update_screen_size(screen)
                    continue
            if state in ("GAME_OVER_OVERLAY", "POST_GAME_DIALOG"):
                btn = select_post_game_button(screen)
                if btn:
                    self.log(f"Dismissing post-game screen via '{btn.clean_label}'...")
                    tr = self.pinky.tap(ref=btn.ref, intent=f"Tap {btn.clean_label}")
                    screen = tr.parsed_screen()
                    self._update_screen_size(screen)
                    continue
            # Otherwise wait briefly and re-observe
            tr = self.pinky.observe(wait_ms=1500)
            screen = tr.parsed_screen()
            self._update_screen_size(screen)

        return screen

    def start_match_from_lobby(self, lobby_screen: ParsedScreen) -> Tuple[str, ParsedScreen]:
        """Select opponent mode, tap Start Match, and wait for board or cooldown."""
        mode_patterns = MODE_LABELS.get(self.mode, MODE_LABELS["random"])
        mode_btn = lobby_screen.find_element(mode_patterns, role="button")
        if mode_btn and not mode_btn.selected:
            self.log(f"Selecting mode '{mode_btn.clean_label}'...")
            tr = self.pinky.tap(ref=mode_btn.ref, intent=f"Select {self.mode} mode")
            lobby_screen = tr.parsed_screen()
            self._update_screen_size(lobby_screen)

        start_btn = lobby_screen.find_element(START_MATCH_LABELS, role="button")
        if not start_btn:
            raise RuntimeError("Could not find '开始对局' / 'Start match' button in lobby")

        self.log(f"Starting {self.mode} match via '{start_btn.clean_label}'...")
        tr = self.pinky.tap(ref=start_btn.ref, settle_ms=600, intent="Start chess match")
        screen = tr.parsed_screen()
        self._update_screen_size(screen)

        if detect_ui_state(screen) == "COOLDOWN":
            return "COOLDOWN", screen

        # Wait up to 35s for match board ("退出") or cooldown notice
        tr = self.pinky.wait_for(
            any_texts=list(EXIT_MATCH_LABELS) + list(COOLDOWN_SIGNALS),
            timeout_ms=35000,
        )
        screen = tr.parsed_screen()
        self._update_screen_size(screen)
        state = detect_ui_state(screen)
        if state == "COOLDOWN":
            return "COOLDOWN", screen
        if state == "MATCH_ACTIVE":
            return "MATCH_ACTIVE", screen
        return state, screen

    def play_single_game(self, game_index: int, already_in_match: bool = False) -> GameRecord:
        t0 = time.monotonic()
        self.engine.new_game()

        if not already_in_match:
            lobby = self.ensure_in_chess_lobby()
            if detect_ui_state(lobby) != "MATCH_ACTIVE":
                status, screen = self.start_match_from_lobby(lobby)
                if status == "COOLDOWN":
                    sec = extract_cooldown_seconds(screen)
                    cancel = screen.find_element(CANCEL_LABELS, role="button")
                    if cancel:
                        self.pinky.tap(ref=cancel.ref, intent="Dismiss cooldown overlay")
                    return GameRecord(
                        index=game_index,
                        color="?",
                        outcome="cooldown",
                        plies=0,
                        duration_sec=time.monotonic() - t0,
                        note=f"cooldown_sec={sec}",
                    )
                if status != "MATCH_ACTIVE":
                    return GameRecord(
                        index=game_index,
                        color="?",
                        outcome="aborted",
                        plies=0,
                        duration_sec=time.monotonic() - t0,
                        note=f"unexpected_start_state={status}",
                    )

        # Match is now active! Immediately capture initial board, calibrate, and handle move 1.
        tracker = GameTracker(self.engine, move_mode=self.move_mode)
        last_score = ""
        ambiguous_streak = 0
        synced = False
        match_enter_ts = time.monotonic()

        # Sync opening quickly (0..1.5s) so neither White nor Black ever approaches 20s timeout
        while not synced and not self.stop_requested:
            tr = self.pinky.observe(screenshot=True, wait_ms=600)
            screen = tr.parsed_screen()
            self._update_screen_size(screen)
            ui_state = detect_ui_state(screen)
            if ui_state != "MATCH_ACTIVE":
                outcome = infer_game_outcome(screen, last_score)
                return GameRecord(
                    index=game_index,
                    color=tracker.color,
                    outcome=outcome,
                    plies=len(tracker.moves),
                    moves=list(tracker.moves),
                    duration_sec=time.monotonic() - t0,
                    note=f"ended_during_opening:{ui_state}",
                )

            im = tr.first_image()
            if im is None:
                continue

            res = tracker.sync_opening(
                im,
                movetime_ms=self.movetime_ms,
                screen_w=self.screen_w,
                screen_h=self.screen_h,
                y0_override=self.board_y0,
            )
            if tracker.geometry and self.verbose:
                self.log(f"Board geometry: {tracker.geometry.to_dict()}")

            if res.status == "OK":
                synced = True
                last_score = res.score
                self.log(
                    f"Game #{game_index} synced as {res.color.upper()} | "
                    f"opp={res.opp_move or 'none'} -> play {res.best_move} "
                    f"({res.gesture}, {res.score or 'book'})"
                )
                self.execute_move(res, "move 1")
                if self.ponder and res.ponder_move:
                    self.engine.start_ponder(
                        tracker.moves, res.ponder_move, movetime_ms=max(250, self.movetime_ms * 2)
                    )
            elif res.status == "WAIT":
                synced = True
                self.log(f"Game #{game_index} synced as {res.color.upper()} | waiting for opponent...")
            else:
                ambiguous_streak += 1
                self._maybe_save_debug(f"g{game_index}_open_amb_{ambiguous_streak}", tr)
                # Emergency Black move-1 timeout protection: if > 9s elapsed as Black, fire 1...e6!
                if tracker.color == "b" and (time.monotonic() - match_enter_ts) > 9.0 and tracker.geometry:
                    self.log("Opening ambiguous > 9s as Black — firing emergency 1...e6!")
                    b_res = tracker.sync_black_move1(im, "e7e6")
                    if b_res.from_xy and b_res.to_xy:
                        self.execute_move(b_res, "emergency 1...e6")
                        synced = True
                        continue
                if ambiguous_streak >= 4:
                    self.log(f"Opening sync failed repeatedly: {res.details}")
                    return GameRecord(
                        index=game_index,
                        color=tracker.color,
                        outcome="ambiguous",
                        plies=len(tracker.moves),
                        moves=list(tracker.moves),
                        duration_sec=time.monotonic() - t0,
                        note=res.details,
                    )

        # Main move loop
        ambiguous_streak = 0
        wait_streak = 0
        while not self.stop_requested:
            poll_wait = 1100 if wait_streak < 3 else 1800
            tr = self.pinky.observe(screenshot=True, wait_ms=poll_wait)
            screen = tr.parsed_screen()
            self._update_screen_size(screen)
            ui_state = detect_ui_state(screen)

            if ui_state != "MATCH_ACTIVE":
                self.engine.stop_ponder()
                outcome = infer_game_outcome(screen, last_score)
                self.log(
                    f"Game #{game_index} finished ({outcome}) in {len(tracker.moves)} plies "
                    f"[{time.monotonic() - t0:.1f}s] (ui={ui_state})"
                )
                return GameRecord(
                    index=game_index,
                    color=tracker.color,
                    outcome=outcome,
                    plies=len(tracker.moves),
                    moves=list(tracker.moves),
                    duration_sec=time.monotonic() - t0,
                )

            im = tr.first_image()
            if im is None:
                continue

            res = tracker.step(im, movetime_ms=self.movetime_ms)

            if res.status == "WAIT":
                wait_streak += 1
                ambiguous_streak = 0
                continue

            if res.status == "OK":
                wait_streak = 0
                ambiguous_streak = 0
                last_score = res.score
                ply_no = (len(tracker.moves) + 1) // 2
                cache_tag = " [ponder-hit]" if res.from_ponder_cache else ""
                self.log(
                    f"#{game_index} M{ply_no}: opp={res.opp_move} -> {res.best_move} "
                    f"({res.gesture}, {res.score}){cache_tag}"
                )
                self.execute_move(res, f"move {ply_no}")
                if self.ponder and res.ponder_move:
                    self.engine.start_ponder(
                        tracker.moves, res.ponder_move, movetime_ms=max(250, self.movetime_ms * 2)
                    )
                continue

            if res.status == "RETRY_LAST":
                wait_streak = 0
                ambiguous_streak = 0
                self.log(f"#{game_index}: previous move {res.best_move} did not register — retrying via double-tap")
                self.execute_move(res, "retry")
                continue

            if res.status == "GAME_OVER":
                self.engine.stop_ponder()
                self.log(f"#{game_index}: Stockfish reports no legal moves (opp={res.opp_move}); awaiting end screen...")
                time.sleep(1.5)
                continue

            # AMBIGUOUS: tolerate brief piece-slide animation frames before aborting
            ambiguous_streak += 1
            self._maybe_save_debug(f"g{game_index}_step_amb_{ambiguous_streak}", tr)
            self.log(f"#{game_index} AMBIGUOUS ({ambiguous_streak}/4): {res.details}")
            if ambiguous_streak >= 4:
                self.engine.stop_ponder()
                return GameRecord(
                    index=game_index,
                    color=tracker.color,
                    outcome="ambiguous",
                    plies=len(tracker.moves),
                    moves=list(tracker.moves),
                    duration_sec=time.monotonic() - t0,
                    note=res.details,
                )

        self.engine.stop_ponder()
        return GameRecord(
            index=game_index,
            color=tracker.color,
            outcome="cancelled",
            plies=len(tracker.moves),
            moves=list(tracker.moves),
            duration_sec=time.monotonic() - t0,
        )

    def dismiss_post_game_to_lobby(self, max_taps: int = 10) -> None:
        """Click through victory/rank/leaderboard/reward popups until back in lobby."""
        for _ in range(max_taps):
            if self.stop_requested:
                return
            tr = self.pinky.observe(wait_ms=800)
            screen = tr.parsed_screen()
            self._update_screen_size(screen)
            state = detect_ui_state(screen)
            if state == "LOBBY":
                return
            btn = select_post_game_button(screen)
            if btn:
                self.log(f"Post-game tap: '{btn.clean_label}'")
                self.pinky.tap(ref=btn.ref, intent=f"Post-game: {btn.clean_label}")
                continue
            time.sleep(0.8)

    def run_session(self, target_games: int = 1, target_wins: Optional[int] = None) -> List[GameRecord]:
        wins = 0
        game_idx = 0
        while not self.stop_requested:
            if target_wins is not None:
                if wins >= target_wins:
                    break
            elif game_idx >= target_games:
                break

            game_idx += 1
            already_in_match = self.mode == "current" and game_idx == 1
            rec = self.play_single_game(game_idx, already_in_match=already_in_match)
            self.records.append(rec)

            if self.save_dir and rec.moves:
                self.save_dir.mkdir(parents=True, exist_ok=True)
                (self.save_dir / f"game_{game_idx}_{rec.outcome}.json").write_text(
                    json.dumps(rec.__dict__, indent=2), encoding="utf-8"
                )

            if rec.outcome == "win":
                wins += 1
            elif rec.outcome == "cooldown":
                sec_str = rec.note.split("=", 1)[-1]
                sec = int(sec_str) if sec_str.isdigit() else 900
                if self.wait_cooldown and not self.stop_requested:
                    self.log(f"Matchmaking cooldown detected (~{sec // 60}m {sec % 60}s). Sleeping...")
                    wake_at = time.monotonic() + sec + 15
                    while time.monotonic() < wake_at and not self.stop_requested:
                        time.sleep(min(5.0, max(0.5, wake_at - time.monotonic())))
                    game_idx -= 1
                    continue
                self.log(
                    f"Blocked by Duolingo matchmaking cooldown ({rec.note}). "
                    "Stopping cleanly (pass --wait-cooldown to sleep and resume automatically)."
                )
                break
            elif rec.outcome in ("ambiguous", "aborted", "cancelled"):
                self.log(f"Stopping session due to {rec.outcome}: {rec.note}")
                break

            # Return to lobby if more games are scheduled
            need_more = (
                (target_wins is not None and wins < target_wins)
                or (target_wins is None and game_idx < target_games)
            )
            if self.mode == "current":
                break
            if need_more and not self.stop_requested:
                self.dismiss_post_game_to_lobby()

        return self.records


def parse_human_delay(val: str) -> Tuple[float, float]:
    parts = [p.strip() for p in val.split(",")]
    if len(parts) == 1:
        x = float(parts[0])
        return x, x
    if len(parts) == 2:
        return float(parts[0]), float(parts[1])
    raise argparse.ArgumentTypeError("human-delay must be SEC or MIN,MAX")


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Autonomous Duolingo Chess player via Pinky MCP + local Stockfish"
    )
    p.add_argument("--games", type=int, default=1, help="Number of games to play (default: 1)")
    p.add_argument("--wins", type=int, default=None, help="Play until reaching N wins (overrides --games)")
    p.add_argument(
        "--mode",
        choices=("random", "oscar", "current"),
        default="random",
        help="random=随机对手, oscar=挑战奥斯卡, current=接管当前进行中的棋局",
    )
    p.add_argument("--movetime", type=int, default=150, help="Stockfish search time per move in ms")
    p.add_argument("--skill-level", type=int, default=20, help="Stockfish Skill Level 0..20 (default: 20)")
    p.add_argument("--threads", type=int, default=2, help="Stockfish threads (default: 2)")
    p.add_argument(
        "--move-mode",
        choices=("hybrid", "tap", "drag"),
        default="hybrid",
        help="hybrid=短步拖动+长步双击(默认), tap=全程双击, drag=全程拖动",
    )
    p.add_argument("--ponder", action=argparse.BooleanOptionalAction, default=True, help="Background pondering")
    p.add_argument("--human-delay", type=parse_human_delay, default=(0.0, 0.0), help="Optional pre-move delay MIN,MAX sec")
    p.add_argument("--device", type=str, default=None, help="Pinky phone device name or ID")
    p.add_argument("--pinky-bin", type=str, default=None, help="Path to Pinky binary")
    p.add_argument("--stockfish", type=str, default=None, help="Path to Stockfish binary")
    p.add_argument("--board-y0", type=float, default=None, help="Manual board top Y in screen px")
    p.add_argument("--wait-cooldown", action="store_true", help="Sleep through matchmaking cooldowns")
    p.add_argument("--dry-run", action="store_true", help="Observe and compute without tapping moves")
    p.add_argument("--save-dir", type=Path, default=None, help="Directory for debug logs/screenshots")
    p.add_argument("--verbose", action="store_true", help="Enable verbose diagnostics")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    pinky_cmd = [args.pinky_bin, "mcp"] if args.pinky_bin else None

    task_desc = (
        f"Duolingo Chess ({args.mode}, target={args.wins} wins)"
        if args.wins is not None
        else f"Duolingo Chess ({args.mode}, {args.games} game(s))"
    )

    outcome_for_pinky = "done"
    summary = "Session finished."

    try:
        with StockfishEngine(
            args.stockfish, threads=args.threads, skill_level=args.skill_level
        ) as engine, PinkyMCPClient(command=pinky_cmd, verbose=args.verbose) as pinky:
            player = DuolingoAutoPlayer(
                pinky,
                engine,
                mode=args.mode,
                movetime_ms=args.movetime,
                move_mode=args.move_mode,
                ponder=args.ponder,
                human_delay=args.human_delay,
                board_y0=args.board_y0,
                wait_cooldown=args.wait_cooldown,
                dry_run=args.dry_run,
                save_dir=args.save_dir,
                verbose=args.verbose,
            )

            def _handle_sig(signum: int, _frame: object) -> None:
                player.log(f"Received signal {signum}; stopping cleanly and releasing phone...")
                player.stop_requested = True

            signal.signal(signal.SIGINT, _handle_sig)
            signal.signal(signal.SIGTERM, _handle_sig)

            conn = pinky.connect(
                task=task_desc,
                device=args.device,
                apps=["Duolingo", DUOLINGO_BUNDLE_ID],
            )
            if conn.is_error or "lease_held" in conn.text or "device_paused" in conn.text:
                print(f"[error] phone_connect failed:\n{conn.text}", file=sys.stderr)
                return 2

            try:
                records = player.run_session(target_games=args.games, target_wins=args.wins)
                wins = sum(1 for r in records if r.outcome == "win")
                summary = (
                    f"Played {len(records)} Duolingo Chess game(s): "
                    f"{wins} win(s); outcomes={[r.outcome for r in records]}."
                )
                if player.stop_requested:
                    outcome_for_pinky = "cancelled"
                elif any(r.outcome in ("cooldown", "ambiguous", "aborted") for r in records):
                    outcome_for_pinky = "partial"
                player.log(summary)
            finally:
                pinky.release(outcome=outcome_for_pinky, summary=summary)
        return 0
    except (FileNotFoundError, PinkyMCPError, RuntimeError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
