#!/usr/bin/env python3
"""Duolingo Chess vision engine and persistent Stockfish UCI controller.

Provides:
1. Dynamic 8x8 board calibration for arbitrary portrait phone resolutions
   (with fallback to verified Duolingo iOS proportions).
2. Resolution-independent light/dark mode piece occupancy & yellow-highlight
   classification using only Pillow (PIL) and Python stdlib.
3. Persistent Stockfish UCI subprocess with optional background pondering
   (precomputing best replies while the opponent is thinking).
4. Incremental legal-move matching, retry detection, promotion disambiguation,
   and gesture planning (fast short drag vs. zero-drop double-tap).
5. Drop-in CLI subcommands (`sync1`, `sync_b1`, `step`, `new`, `undo`, `play`,
   `calibrate`, `inspect`) so LLM agents can also drive it step-by-step.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from PIL import Image

# Verified reference geometry from iPhone 1170x2532 (Duolingo iOS portrait)
REF_SCREEN_W = 1170
REF_SCREEN_H = 2532
REF_BOARD_Y0 = 832.0
REF_Y0_RATIO = REF_BOARD_Y0 / REF_SCREEN_H  # ~0.328594

DEFAULT_STATE_FILE = Path.home() / ".cache" / "duolingo-chess" / "game_state.json"

COMMON_WHITE_FIRST_MOVES = (
    "e2e4",
    "d2d4",
    "g1f3",
    "c2c4",
    "e2e3",
    "d2d3",
    "b1c3",
    "f2f4",
    "b2b3",
    "g2g3",
    "c2c3",
    "a2a3",
    "h2h3",
    "f2f3",
    "a2a4",
    "h2h4",
    "b2b4",
    "g2g4",
    "b1a3",
    "g1h3",
)


@dataclass(frozen=True)
class BoardGeometry:
    """Pixel geometry of the 8x8 board in image coordinates plus screen scaling."""

    img_w: int
    img_h: int
    x0: float
    y0: float
    board_size: float
    screen_w: int
    screen_h: int
    calibrated: bool = False
    confidence: float = 0.0

    @property
    def sq(self) -> float:
        return self.board_size / 8.0

    @property
    def scale_x(self) -> float:
        return self.screen_w / float(self.img_w)

    @property
    def scale_y(self) -> float:
        return self.screen_h / float(self.img_h)

    @classmethod
    def default_for(
        cls,
        img_w: int,
        img_h: int,
        screen_w: Optional[int] = None,
        screen_h: Optional[int] = None,
        y0_override: Optional[float] = None,
        x0_override: float = 0.0,
        board_size_override: Optional[float] = None,
    ) -> "BoardGeometry":
        sw = screen_w or img_w
        sh = screen_h or img_h
        board_size = float(board_size_override) if board_size_override else float(img_w)
        if y0_override is not None:
            # y0_override is specified in screen pixels; map to image pixels.
            y0_img = float(y0_override) * (img_h / float(sh))
            calibrated = True
            conf = 1.0
        else:
            y0_img = img_h * REF_Y0_RATIO
            calibrated = False
            conf = 0.0
        x0_img = float(x0_override) * (img_w / float(sw))
        return cls(
            img_w=img_w,
            img_h=img_h,
            x0=x0_img,
            y0=y0_img,
            board_size=board_size,
            screen_w=sw,
            screen_h=sh,
            calibrated=calibrated,
            confidence=conf,
        )

    def sq_to_img_xy(self, sq_name: str, my_color: str = "w") -> Tuple[float, float]:
        f = ord(sq_name[0]) - ord("a")
        r = int(sq_name[1]) - 1
        if my_color == "w":
            col, row = f, 7 - r
        else:
            col, row = 7 - f, r
        return self.x0 + (col + 0.5) * self.sq, self.y0 + (row + 0.5) * self.sq

    def sq_to_screen_xy(self, sq_name: str, my_color: str = "w") -> Tuple[int, int]:
        ix, iy = self.sq_to_img_xy(sq_name, my_color)
        return int(round(ix * self.scale_x)), int(round(iy * self.scale_y))

    def promotion_choice_screen_xy(
        self, to_sq: str, promo_piece: str, my_color: str = "w"
    ) -> Tuple[int, int]:
        """Return screen coordinates for Duolingo's vertical promotion selector.

        When promoting on rank 8 (as White) or rank 1 (as Black), Duolingo opens
        a 4-square vertical picker anchored on the destination file starting at
        the promotion square and extending inward: Q (0), R (1), B (2), N (3).
        """
        promo_order = {"q": 0, "r": 1, "b": 2, "n": 3}
        idx = promo_order.get(promo_piece.lower(), 0)
        f = ord(to_sq[0]) - ord("a")
        r = int(to_sq[1]) - 1
        if my_color == "w":
            col = f
            base_row = 7 - r
        else:
            col = 7 - f
            base_row = r
        # Extend inward from top edge (row 0 -> +idx) or bottom edge (row 7 -> -idx).
        row = base_row + idx if base_row <= 3 else base_row - idx
        row = max(0, min(7, row))
        ix = self.x0 + (col + 0.5) * self.sq
        iy = self.y0 + (row + 0.5) * self.sq
        return int(round(ix * self.scale_x)), int(round(iy * self.scale_y))

    def to_dict(self) -> Dict[str, object]:
        return {
            "img_w": self.img_w,
            "img_h": self.img_h,
            "x0": round(self.x0, 2),
            "y0": round(self.y0, 2),
            "board_size": round(self.board_size, 2),
            "screen_w": self.screen_w,
            "screen_h": self.screen_h,
            "calibrated": self.calibrated,
            "confidence": round(self.confidence, 3),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> "BoardGeometry":
        return cls(
            img_w=int(data["img_w"]),
            img_h=int(data["img_h"]),
            x0=float(data["x0"]),
            y0=float(data["y0"]),
            board_size=float(data["board_size"]),
            screen_w=int(data["screen_w"]),
            screen_h=int(data["screen_h"]),
            calibrated=bool(data.get("calibrated", False)),
            confidence=float(data.get("confidence", 0.0)),
        )


def colrow_to_sq(col: int, row: int, my_color: str = "w") -> str:
    if my_color == "w":
        f, r = col, 7 - row
    else:
        f, r = 7 - col, row
    return chr(ord("a") + f) + str(r + 1)


def fen_to_board(fen: str) -> Dict[str, str]:
    board: Dict[str, str] = {}
    rows = fen.split()[0].split("/")
    for r_idx, row_str in enumerate(rows):
        rank = 8 - r_idx
        f_idx = 0
        for ch in row_str:
            if ch.isdigit():
                for _ in range(int(ch)):
                    board[chr(ord("a") + f_idx) + str(rank)] = "."
                    f_idx += 1
            else:
                board[chr(ord("a") + f_idx) + str(rank)] = "w" if ch.isupper() else "b"
                f_idx += 1
    return board


def _rgb_dist(a: Tuple[float, float, float], b: Tuple[float, float, float]) -> float:
    return abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])


def _score_board_candidate(
    pix, w: int, h: int, x0: float, y0: float, board_size: float
) -> float:
    """Score how strongly region (x0, y0, board_size) matches an 8x8 checkerboard.

    Samples corner points inside each of the 64 squares (avoiding piece icons in
    the center) and rewards:
      1. High color separation between even and odd parity squares.
      2. Tight color consistency within even squares and within odd squares
         (robustly trimming outlier highlighted squares).
      3. Strong contrast right across the top (y0) and bottom (y0 + board_size)
         board borders so the band doesn't drift by +/- 1 square.
    """
    sq = board_size / 8.0
    if y0 < 8 or y0 + board_size >= h - 8 or sq < 20:
        return -1e9

    even_cols: List[Tuple[float, float, float]] = []
    odd_cols: List[Tuple[float, float, float]] = []
    # Sample top-left and bottom-right inner corners (at ~14% inside each square)
    off = max(2, int(round(sq * 0.36)))

    for row in range(8):
        cy = y0 + (row + 0.5) * sq
        for col in range(8):
            cx = x0 + (col + 0.5) * sq
            samples = []
            for dx, dy in ((-off, -off), (off, -off), (-off, off), (off, off)):
                px = min(w - 1, max(0, int(round(cx + dx))))
                py = min(h - 1, max(0, int(round(cy + dy))))
                samples.append(pix[px, py])
            med = (
                statistics.median(s[0] for s in samples),
                statistics.median(s[1] for s in samples),
                statistics.median(s[2] for s in samples),
            )
            if (row + col) % 2 == 0:
                even_cols.append(med)
            else:
                odd_cols.append(med)

    even_med = (
        statistics.median(c[0] for c in even_cols),
        statistics.median(c[1] for c in even_cols),
        statistics.median(c[2] for c in even_cols),
    )
    odd_med = (
        statistics.median(c[0] for c in odd_cols),
        statistics.median(c[1] for c in odd_cols),
        statistics.median(c[2] for c in odd_cols),
    )
    sep = _rgb_dist(even_med, odd_med)
    if sep < 18.0:
        return -1e6

    # Trimmed within-parity dispersion (ignore up to 4 highlighted squares per parity)
    even_d = sorted(_rgb_dist(c, even_med) for c in even_cols)[:28]
    odd_d = sorted(_rgb_dist(c, odd_med) for c in odd_cols)[:28]
    within = (sum(even_d) + sum(odd_d)) / float(len(even_d) + len(odd_d))

    # Border verification: pixels just INSIDE top/bottom rows should match
    # expected parity color, whereas pixels just OUTSIDE should break parity.
    margin_in = max(2, int(round(sq * 0.08)))
    margin_out = max(3, int(round(sq * 0.10)))
    top_in_err = 0.0
    bot_in_err = 0.0
    top_out_match = 0.0
    bot_out_match = 0.0
    for col in range(8):
        cx = min(w - 1, max(0, int(round(x0 + (col + 0.5) * sq))))
        exp_top = even_med if (0 + col) % 2 == 0 else odd_med
        exp_bot = even_med if (7 + col) % 2 == 0 else odd_med

        p_top_in = pix[cx, min(h - 1, max(0, int(round(y0 + margin_in))))]
        p_bot_in = pix[cx, min(h - 1, max(0, int(round(y0 + board_size - margin_in))))]
        p_top_out = pix[cx, min(h - 1, max(0, int(round(y0 - margin_out))))]
        p_bot_out = pix[cx, min(h - 1, max(0, int(round(y0 + board_size + margin_out))))]

        top_in_err += _rgb_dist(p_top_in, exp_top)
        bot_in_err += _rgb_dist(p_bot_in, exp_bot)
        # Penalize if outside row still looks like a shifted checkerboard row!
        exp_above = even_med if (1 + col) % 2 == 0 else odd_med
        exp_below = even_med if (6 + col) % 2 == 0 else odd_med
        if _rgb_dist(p_top_out, exp_above) < 25.0:
            top_out_match += 1.0
        if _rgb_dist(p_bot_out, exp_below) < 25.0:
            bot_out_match += 1.0

    border_in_avg = (top_in_err + bot_in_err) / 16.0
    # Reject shifted board candidates where outside rows continue the checkerboard
    shift_penalty = (top_out_match + bot_out_match) * 35.0
    # Mild prior near Duolingo's typical vertical placement (~33% of height)
    expected_y0 = h * REF_Y0_RATIO
    prior_penalty = abs(y0 - expected_y0) / float(h) * 10.0

    return sep * 1.4 - within * 2.5 - border_in_avg * 0.8 - shift_penalty - prior_penalty


def calibrate_board(
    image: Image.Image,
    screen_w: Optional[int] = None,
    screen_h: Optional[int] = None,
    y0_override: Optional[float] = None,
) -> BoardGeometry:
    """Auto-detect 8x8 board bounding box on a Duolingo Chess screenshot."""
    im = image.convert("RGB")
    w, h = im.size
    sw = screen_w or w
    sh = screen_h or h

    if y0_override is not None:
        return BoardGeometry.default_for(w, h, sw, sh, y0_override=y0_override)

    pix = im.load()
    board_size = float(w)
    x0 = 0.0

    # Coarse scan over portrait board zone [16%..46% of height]
    y_min = max(12, int(h * 0.16))
    y_max = min(h - int(board_size) - 12, int(h * 0.46))
    if y_max <= y_min:
        return BoardGeometry.default_for(w, h, sw, sh)

    step = max(2, int(round(h / 400.0)))
    scored: List[Tuple[float, int]] = []
    for y_cand in range(y_min, y_max + 1, step):
        sc = _score_board_candidate(pix, w, h, x0, float(y_cand), board_size)
        scored.append((sc, y_cand))

    scored.sort(reverse=True)
    # Fine 1px scan around top 3 coarse peaks
    best_score = -1e9
    best_y0 = int(round(h * REF_Y0_RATIO))
    checked = set()
    for _, peak_y in scored[:3]:
        for y_cand in range(max(y_min, peak_y - step * 2), min(y_max, peak_y + step * 2) + 1):
            if y_cand in checked:
                continue
            checked.add(y_cand)
            sc = _score_board_candidate(pix, w, h, x0, float(y_cand), board_size)
            if sc > best_score:
                best_score = sc
                best_y0 = y_cand

    # If confidence is reasonable (> 15), use calibrated y0; otherwise fallback
    if best_score > 15.0:
        # Refine exact top edge where board color starts
        sq = board_size / 8.0
        refined_y0 = _refine_top_edge(pix, w, h, x0, best_y0, sq)
        conf = min(1.0, max(0.0, best_score / 120.0))
        return BoardGeometry(
            img_w=w,
            img_h=h,
            x0=x0,
            y0=float(refined_y0),
            board_size=board_size,
            screen_w=sw,
            screen_h=sh,
            calibrated=True,
            confidence=conf,
        )

    return BoardGeometry.default_for(w, h, sw, sh)


def _refine_top_edge(pix, w: int, h: int, x0: float, approx_y0: int, sq: float) -> int:
    """Snap approx_y0 to the sharp horizontal transition at the top of rank 8/1."""
    search_r = max(4, int(round(sq * 0.12)))
    best_y = approx_y0
    best_grad = -1.0
    xs = [min(w - 1, max(0, int(round(x0 + (c + 0.5) * sq)))) for c in range(8)]
    for y in range(max(2, approx_y0 - search_r), min(h - 3, approx_y0 + search_r) + 1):
        grad = 0.0
        for cx in xs:
            above = pix[cx, y - 2]
            below = pix[cx, y + 2]
            grad += _rgb_dist(above, below)
        if grad > best_grad:
            best_grad = grad
            best_y = y
    return best_y


def classify_board_image(
    image_or_path: Image.Image | str | Path,
    my_color: str = "w",
    geometry: Optional[BoardGeometry] = None,
) -> Tuple[Dict[str, str], Dict[str, int], BoardGeometry]:
    """Classify each of the 64 squares as 'w', 'b', or '.' plus yellow highlight count.

    Uses proportional offsets relative to `geometry.sq` so it works identically
    across iPhone/Android resolutions and downscaled screenshots.
    """
    im = (
        image_or_path.convert("RGB")
        if isinstance(image_or_path, Image.Image)
        else Image.open(image_or_path).convert("RGB")
    )
    w, h = im.size
    geom = geometry or BoardGeometry.default_for(w, h)
    if geom.img_w != w or geom.img_h != h:
        # Adapt geometry proportionally if screenshot resolution changed
        geom = BoardGeometry(
            img_w=w,
            img_h=h,
            x0=geom.x0 * (w / float(geom.img_w)),
            y0=geom.y0 * (h / float(geom.img_h)),
            board_size=geom.board_size * (w / float(geom.img_w)),
            screen_w=geom.screen_w,
            screen_h=geom.screen_h,
            calibrated=geom.calibrated,
            confidence=geom.confidence,
        )

    pix = im.load()
    bg_x = min(w - 1, max(0, int(round(w * 0.043))))
    bg_y = min(h - 1, max(0, int(round(geom.y0 * 0.48))))
    bg = pix[bg_x, bg_y]
    dark_mode = sum(bg) < 300

    sq = geom.sq
    # 19x19 center grid matching [-36..36 step 4] at sq=146.25 (~±0.246 * sq)
    grid_fracs = [(-0.246 + i * (0.492 / 18.0)) for i in range(19)]
    # 6x6 corner offsets matching (-62, -56, -48, 48, 56, 62) at sq=146.25
    corner_fracs = (-0.424, -0.383, -0.328, 0.328, 0.383, 0.424)

    occ: Dict[str, str] = {}
    yellow: Dict[str, int] = {}

    for row in range(8):
        cy = geom.y0 + (row + 0.5) * sq
        for col in range(8):
            sq_name = colrow_to_sq(col, row, my_color)
            cx = geom.x0 + (col + 0.5) * sq

            if dark_mode:
                bright_cnt = 0
                med_cnt = 0
                for fx in grid_fracs:
                    px = min(w - 1, max(0, int(round(cx + fx * sq))))
                    for fy in grid_fracs:
                        py = min(h - 1, max(0, int(round(cy + fy * sq))))
                        r, g, b = pix[px, py]
                        lum = (r + g + b) / 3.0
                        if lum > 175:
                            bright_cnt += 1
                        elif lum > 72 and (r - b) < 12:
                            med_cnt += 1
                if bright_cnt >= 15:
                    occ[sq_name] = "w"
                elif med_cnt >= 25:
                    occ[sq_name] = "b"
                else:
                    occ[sq_name] = "."

                yel_cnt = 0
                for fx in corner_fracs:
                    px = int(round(cx + fx * sq))
                    if not (0 <= px < w):
                        continue
                    for fy in corner_fracs:
                        py = int(round(cy + fy * sq))
                        if 0 <= py < h:
                            r, g, b = pix[px, py]
                            if r > 65 and (r - b) > 8 and (g - b) > 4:
                                yel_cnt += 1
                yellow[sq_name] = yel_cnt
            else:
                dark_cnt = 0
                white_outline_cnt = 0
                for fx in grid_fracs:
                    px = min(w - 1, max(0, int(round(cx + fx * sq))))
                    for fy in grid_fracs:
                        py = min(h - 1, max(0, int(round(cy + fy * sq))))
                        r, g, b = pix[px, py]
                        if r < 140 and g < 140 and b < 140:
                            dark_cnt += 1
                        elif (
                            150 <= r <= 225
                            and 160 <= g <= 230
                            and 168 <= b <= 238
                            and (r + g + b) < 670
                        ):
                            white_outline_cnt += 1
                if dark_cnt >= 15:
                    occ[sq_name] = "b"
                elif white_outline_cnt >= 12:
                    occ[sq_name] = "w"
                else:
                    occ[sq_name] = "."

                yel_cnt = 0
                for fx in corner_fracs:
                    px = int(round(cx + fx * sq))
                    if not (0 <= px < w):
                        continue
                    for fy in corner_fracs:
                        py = int(round(cy + fy * sq))
                        if 0 <= py < h:
                            r, g, b = pix[px, py]
                            if r > 225 and g > 210 and (r - b) > 20 and (g - b) > 15:
                                yel_cnt += 1
                yellow[sq_name] = yel_cnt

    return occ, yellow, geom


def detect_my_color(
    image_or_path: Image.Image | str | Path,
    geometry: Optional[BoardGeometry] = None,
) -> Tuple[str, Tuple[int, int, int, int], BoardGeometry]:
    """Infer whether we are playing White ('w') or Black ('b') from initial/early ranks."""
    occ_w, _, geom = classify_board_image(image_or_path, "w", geometry)
    bottom_w = sum(1 for f in "abcdefgh" for r in ("1", "2") if occ_w[f + r] == "w")
    bottom_b = sum(1 for f in "abcdefgh" for r in ("1", "2") if occ_w[f + r] == "b")
    top_w = sum(1 for f in "abcdefgh" for r in ("7", "8") if occ_w[f + r] == "w")
    top_b = sum(1 for f in "abcdefgh" for r in ("7", "8") if occ_w[f + r] == "b")
    color = "w" if (bottom_w + top_b) >= (bottom_b + top_w) else "b"
    return color, (bottom_w, bottom_b, top_w, top_b), geom


@dataclass(frozen=True)
class MoveAnalysis:
    bestmove: Optional[str]
    ponder: Optional[str]
    score: str
    pv: str
    from_ponder_cache: bool = False


def find_stockfish(explicit_path: Optional[str] = None) -> str:
    candidates = [
        explicit_path,
        os.environ.get("STOCKFISH_PATH"),
        shutil.which("stockfish"),
        "/opt/homebrew/bin/stockfish",
        "/usr/local/bin/stockfish",
        "/usr/bin/stockfish",
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return path
    raise FileNotFoundError(
        "Stockfish binary not found. Install via `brew install stockfish` or pass --stockfish."
    )


class StockfishEngine:
    """Persistent, thread-safe Stockfish UCI process with background pondering cache."""

    def __init__(
        self,
        binary_path: Optional[str] = None,
        threads: int = 2,
        hash_mb: int = 64,
        skill_level: int = 20,
    ) -> None:
        self.binary_path = find_stockfish(binary_path)
        self.threads = max(1, int(threads))
        self.hash_mb = max(16, int(hash_mb))
        self.skill_level = max(0, min(20, int(skill_level)))

        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._ponder_thread: Optional[threading.Thread] = None
        self._ponder_cancel = threading.Event()
        self._ponder_cache: Dict[Tuple[str, ...], MoveAnalysis] = {}

        self._start()

    def _start(self) -> None:
        self._proc = subprocess.Popen(
            [self.binary_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        self._send("uci")
        self._read_until("uciok")
        self._send(f"setoption name Threads value {self.threads}")
        self._send(f"setoption name Hash value {self.hash_mb}")
        if self.skill_level < 20:
            self._send(f"setoption name Skill Level value {self.skill_level}")
        self._send("isready")
        self._read_until("readyok")

    def _ensure_alive(self) -> None:
        if self._proc is None or self._proc.poll() is not None:
            self._start()

    def _send(self, cmd: str) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        self._proc.stdin.write(cmd + "\n")
        self._proc.stdin.flush()

    def _read_until(self, prefix: str) -> List[str]:
        assert self._proc is not None and self._proc.stdout is not None
        lines: List[str] = []
        for raw in self._proc.stdout:
            line = raw.rstrip("\r\n")
            lines.append(line)
            if line.startswith(prefix):
                break
        return lines

    def new_game(self) -> None:
        self.stop_ponder()
        with self._lock:
            self._ensure_alive()
            self._ponder_cache.clear()
            self._send("ucinewgame")
            self._send("isready")
            self._read_until("readyok")

    @staticmethod
    def _pos_cmd(moves: Sequence[str]) -> str:
        return "position startpos" + (f" moves {' '.join(moves)}" if moves else "")

    def get_fen_and_legal(self, moves: Sequence[str]) -> Tuple[str, List[str]]:
        self.stop_ponder()
        with self._lock:
            self._ensure_alive()
            self._send(self._pos_cmd(moves))
            self._send("d")
            self._send("go perft 1")
            self._send("isready")
            lines = self._read_until("readyok")

        fen = ""
        legal: List[str] = []
        for line in lines:
            if line.startswith("Fen: "):
                fen = line[5:].strip()
            elif ": 1" in line:
                tok = line.split(":", 1)[0].strip()
                if len(tok) in (4, 5) and tok[0] in "abcdefgh" and tok[2] in "abcdefgh":
                    legal.append(tok)
        return fen, legal

    def get_fens_after_moves(
        self, base_moves: Sequence[str], candidate_moves: Sequence[str]
    ) -> List[str]:
        if not candidate_moves:
            return []
        self.stop_ponder()
        prefix = self._pos_cmd(base_moves)
        with self._lock:
            self._ensure_alive()
            for m in candidate_moves:
                cmd = f"{prefix} {m}" if base_moves else f"position startpos moves {m}"
                self._send(cmd)
                self._send("d")
            self._send("isready")
            lines = self._read_until("readyok")
        return [line[5:].strip() for line in lines if line.startswith("Fen: ")]

    def _search_locked(self, moves: Sequence[str], movetime_ms: int) -> MoveAnalysis:
        self._ensure_alive()
        self._send(self._pos_cmd(moves))
        self._send(f"go movetime {max(10, int(movetime_ms))}")
        lines = self._read_until("bestmove ")

        best: Optional[str] = None
        ponder: Optional[str] = None
        score = ""
        pv = ""
        for line in lines:
            if " score " in line and " pv " in line:
                parts = line.split()
                try:
                    si = parts.index("score")
                    score = " ".join(parts[si + 1 : si + 3])
                    pi = parts.index("pv")
                    pv = " ".join(parts[pi + 1 : pi + 6])
                except ValueError:
                    pass
            elif line.startswith("bestmove "):
                parts = line.split()
                best = parts[1] if len(parts) > 1 else None
                if "ponder" in parts:
                    p_idx = parts.index("ponder")
                    if p_idx + 1 < len(parts):
                        ponder = parts[p_idx + 1]
                break

        if best == "(none)":
            best = None
        return MoveAnalysis(bestmove=best, ponder=ponder, score=score, pv=pv)

    def get_best_move(self, moves: Sequence[str], movetime_ms: int = 150) -> MoveAnalysis:
        key = tuple(moves)
        self.stop_ponder()
        with self._lock:
            cached = self._ponder_cache.pop(key, None)
            if cached is not None:
                return MoveAnalysis(
                    bestmove=cached.bestmove,
                    ponder=cached.ponder,
                    score=cached.score,
                    pv=cached.pv,
                    from_ponder_cache=True,
                )
            return self._search_locked(moves, movetime_ms)

    def start_ponder(
        self, moves_after_ours: Sequence[str], expected_opp_move: str, movetime_ms: int = 400
    ) -> None:
        """Precompute our response to `expected_opp_move` in a background thread."""
        if not expected_opp_move or expected_opp_move == "(none)":
            return
        self.stop_ponder()
        target_moves = tuple(moves_after_ours) + (expected_opp_move,)
        self._ponder_cancel.clear()

        def _worker() -> None:
            if self._ponder_cancel.is_set():
                return
            with self._lock:
                if self._ponder_cancel.is_set():
                    return
                try:
                    res = self._search_locked(target_moves, movetime_ms)
                    if not self._ponder_cancel.is_set() and res.bestmove:
                        self._ponder_cache[target_moves] = res
                except Exception:
                    pass

        self._ponder_thread = threading.Thread(
            target=_worker, name="sf-ponder", daemon=True
        )
        self._ponder_thread.start()

    def stop_ponder(self) -> None:
        self._ponder_cancel.set()
        t = self._ponder_thread
        if t is not None and t.is_alive():
            # Interrupt any in-flight `go movetime` promptly
            try:
                if self._proc is not None and self._proc.poll() is None and self._proc.stdin:
                    self._proc.stdin.write("stop\n")
                    self._proc.stdin.flush()
            except Exception:
                pass
            t.join(timeout=2.0)
        self._ponder_thread = None

    def close(self) -> None:
        self.stop_ponder()
        with self._lock:
            if self._proc is not None:
                proc = self._proc
                self._proc = None
                try:
                    if proc.poll() is None and proc.stdin is not None:
                        proc.stdin.write("quit\n")
                        proc.stdin.flush()
                        proc.wait(timeout=2.0)
                except Exception:
                    proc.kill()
                    proc.wait(timeout=2.0)
                finally:
                    for stream in (proc.stdin, proc.stdout, proc.stderr):
                        if stream is not None:
                            try:
                                stream.close()
                            except Exception:
                                pass

    def __enter__(self) -> "StockfishEngine":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def choose_gesture_mode(
    uci_move: str,
    move_mode: str = "hybrid",
    is_retry: bool = False,
    from_piece_is_king: bool = False,
) -> str:
    """Decide whether to execute a move with 'drag' or 'tap' (double-tap).

    Hybrid policy (from real-world iOS Duolingo testing):
    - Retries, promotions, castling, knight jumps, and long slides (>= 2 squares)
      use double-tap (`phone_batch`) to eliminate mid-drag drops.
    - Single-square moves (Chebyshev distance == 1) and simple 2-square pawn
      pushes from rank 2/7 use fast `drag` for speed with zero drop ambiguity.
    """
    if is_retry or move_mode == "tap":
        return "tap"
    if len(uci_move) == 5:  # Promotion always uses tap so picker is predictable
        return "tap"
    if move_mode == "drag":
        return "drag"

    f1, r1 = ord(uci_move[0]) - ord("a"), int(uci_move[1])
    f2, r2 = ord(uci_move[2]) - ord("a"), int(uci_move[3])
    df, dr = abs(f2 - f1), abs(r2 - r1)
    cheb = max(df, dr)

    # Castling (e1g1, e1c1, e8g8, e8c8)
    if from_piece_is_king or (uci_move in ("e1g1", "e1c1", "e8g8", "e8c8") and df == 2 and dr == 0):
        return "tap"
    # Adjacent 1-square moves cannot drop on an intermediate square
    if cheb == 1:
        return "drag"
    # Opening 2-square pawn pushes (rank 2->4 or 7->5 on same file)
    if df == 0 and dr == 2 and r1 in (2, 7):
        return "drag"
    return "tap"


@dataclass
class StepResult:
    status: str  # OK | WAIT | RETRY_LAST | GAME_OVER | AMBIGUOUS
    color: str
    opp_move: Optional[str] = None
    best_move: Optional[str] = None
    ponder_move: Optional[str] = None
    score: str = ""
    pv: str = ""
    from_xy: Optional[Tuple[int, int]] = None
    to_xy: Optional[Tuple[int, int]] = None
    promo_xy: Optional[Tuple[int, int]] = None
    gesture: str = "tap"
    from_ponder_cache: bool = False
    assumed_queen_promo: bool = False
    details: str = ""


class GameTracker:
    """Stateful single-game tracker combining vision matching with StockfishEngine."""

    def __init__(
        self,
        engine: StockfishEngine,
        color: str = "w",
        moves: Optional[List[str]] = None,
        geometry: Optional[BoardGeometry] = None,
        move_mode: str = "hybrid",
    ) -> None:
        self.engine = engine
        self.color = color
        self.moves: List[str] = list(moves or [])
        self.geometry = geometry
        self.move_mode = move_mode
        self.last_assumed_promo_idx: Optional[int] = None

    def _match_moves(
        self,
        moves_list: Sequence[str],
        img_occ: Dict[str, str],
        img_yel: Dict[str, int],
    ) -> Tuple[int, List[Tuple[int, int, int, str, str]], str]:
        fen, legal = self.engine.get_fen_and_legal(moves_list)
        cur_occ = fen_to_board(fen)
        cur_mis = sum(1 for sq in cur_occ if cur_occ[sq] != img_occ[sq])
        if cur_mis == 0:
            return 0, [], fen

        fens = self.engine.get_fens_after_moves(moves_list, legal)
        candidates: List[Tuple[int, int, int, str, str]] = []
        for m, m_fen in zip(legal, fens):
            m_occ = fen_to_board(m_fen)
            mis = sum(1 for sq in m_occ if m_occ[sq] != img_occ[sq])
            yel_dst = img_yel.get(m[2:4], 0)
            yel_src = img_yel.get(m[:2], 0)
            candidates.append((mis, -yel_dst, -yel_src, m, m_fen))
        candidates.sort()
        return cur_mis, candidates[:6], fen

    @staticmethod
    def _pick_unique_candidate(
        cands: List[Tuple[int, int, int, str, str]]
    ) -> Tuple[Optional[str], bool]:
        """Select the matched move if unambiguous (handling promotion ties)."""
        if not cands or cands[0][0] != 0:
            return None, False
        zeros = [c for c in cands if c[0] == 0]
        if len(zeros) == 1:
            return zeros[0][3], False
        # Distinct yellow highlight on destination breaks ties cleanly
        if zeros[0][1] < zeros[1][1]:
            return zeros[0][3], False
        # Check if all top tied moves are promotion variants of the exact same pawn move
        best_yel = zeros[0][1]
        tied = [c for c in zeros if c[1] == best_yel]
        if all(len(c[3]) == 5 and c[3][:4] == tied[0][3][:4] for c in tied):
            for c in tied:
                if c[3].endswith("q"):
                    return c[3], True
            return tied[0][3], True
        # Secondary tie-break on source-square highlight
        if zeros[0][2] < zeros[1][2]:
            return zeros[0][3], False
        return None, False

    def _build_ok_result(
        self,
        analysis: MoveAnalysis,
        opp_move: Optional[str],
        geom: BoardGeometry,
        is_retry: bool = False,
        assumed_promo: bool = False,
    ) -> StepResult:
        bm = analysis.bestmove
        if not bm:
            return StepResult(
                status="GAME_OVER",
                color=self.color,
                opp_move=opp_move,
                best_move=None,
                score=analysis.score,
                pv=analysis.pv,
            )
        from_xy = geom.sq_to_screen_xy(bm[:2], self.color)
        to_xy = geom.sq_to_screen_xy(bm[2:4], self.color)
        promo_xy = (
            geom.promotion_choice_screen_xy(bm[2:4], bm[4], self.color)
            if len(bm) == 5
            else None
        )
        gesture = choose_gesture_mode(bm, self.move_mode, is_retry=is_retry)
        return StepResult(
            status="OK",
            color=self.color,
            opp_move=opp_move,
            best_move=bm,
            ponder_move=analysis.ponder,
            score=analysis.score,
            pv=analysis.pv,
            from_xy=from_xy,
            to_xy=to_xy,
            promo_xy=promo_xy,
            gesture=gesture,
            from_ponder_cache=analysis.from_ponder_cache,
            assumed_queen_promo=assumed_promo,
        )

    def sync_opening(
        self,
        image_or_path: Image.Image | str | Path,
        movetime_ms: int = 150,
        screen_w: Optional[int] = None,
        screen_h: Optional[int] = None,
        y0_override: Optional[float] = None,
        white_premove: str = "e2e4",
    ) -> StepResult:
        """Calibrate board, detect color, sync opening ply (0..3 plies), and compute move."""
        im = (
            image_or_path.convert("RGB")
            if isinstance(image_or_path, Image.Image)
            else Image.open(image_or_path).convert("RGB")
        )
        geom = self.geometry or calibrate_board(
            im, screen_w=screen_w, screen_h=screen_h, y0_override=y0_override
        )
        self.geometry = geom
        my_color, color_counts, geom = detect_my_color(im, geom)
        self.color = my_color
        self.geometry = geom
        img_occ, img_yel, _ = classify_board_image(im, my_color, geom)

        if my_color == "w":
            m0, _, _ = self._match_moves([], img_occ, img_yel)
            if m0 == 0:
                self.moves = [white_premove]
                analysis = MoveAnalysis(
                    bestmove=white_premove, ponder="e7e5", score="book", pv=white_premove
                )
                return self._build_ok_result(analysis, None, geom)

            m1, c1, _ = self._match_moves([white_premove], img_occ, img_yel)
            if m1 == 0:
                self.moves = [white_premove]
                return StepResult(status="WAIT", color="w", details=f"MOVES={white_premove}")

            opp_m, assumed = self._pick_unique_candidate(c1)
            if opp_m:
                analysis = self.engine.get_best_move([white_premove, opp_m], movetime_ms)
                self.moves = [white_premove, opp_m] + ([analysis.bestmove] if analysis.bestmove else [])
                return self._build_ok_result(analysis, opp_m, geom, assumed_promo=assumed)

            return StepResult(
                status="AMBIGUOUS",
                color="w",
                details=f"m0={m0} m1={m1} color_counts={color_counts} c1={[(c[0], -c[1], c[3]) for c in c1[:3]]}",
            )

        # We are Black
        m0, c0, _ = self._match_moves([], img_occ, img_yel)
        if m0 == 0:
            self.moves = []
            return StepResult(status="WAIT", color="b", details="MOVES=")

        opp_m, assumed = self._pick_unique_candidate(c0)
        if opp_m:
            analysis = self.engine.get_best_move([opp_m], movetime_ms)
            self.moves = [opp_m] + ([analysis.bestmove] if analysis.bestmove else [])
            return self._build_ok_result(analysis, opp_m, geom, assumed_promo=assumed)

        # Fallback: maybe blind Black move 1 (e7e6 or d7d5) already registered!
        for b1 in ("e7e6", "d7d5"):
            for w1 in COMMON_WHITE_FIRST_MOVES:
                m2, c2, _ = self._match_moves([w1, b1], img_occ, img_yel)
                if m2 == 0:
                    self.moves = [w1, b1]
                    return StepResult(status="WAIT", color="b", details=f"MOVES={w1} {b1}")
                w2, assumed2 = self._pick_unique_candidate(c2)
                if w2:
                    analysis = self.engine.get_best_move([w1, b1, w2], movetime_ms)
                    self.moves = [w1, b1, w2] + ([analysis.bestmove] if analysis.bestmove else [])
                    return self._build_ok_result(
                        analysis, f"{w1},{b1},{w2}", geom, assumed_promo=assumed2
                    )

        return StepResult(
            status="AMBIGUOUS",
            color="b",
            details=f"m0={m0} color_counts={color_counts} c0={[(c[0], -c[1], c[3]) for c in c0[:3]]}",
        )

    def sync_black_move1(
        self,
        image_or_path: Image.Image | str | Path,
        committed_move: str = "e7e6",
        screen_w: Optional[int] = None,
        screen_h: Optional[int] = None,
        y0_override: Optional[float] = None,
    ) -> StepResult:
        """Detect White's move 1 before our emergency blind 1...e6 and commit state."""
        im = (
            image_or_path.convert("RGB")
            if isinstance(image_or_path, Image.Image)
            else Image.open(image_or_path).convert("RGB")
        )
        geom = self.geometry or calibrate_board(
            im, screen_w=screen_w, screen_h=screen_h, y0_override=y0_override
        )
        self.geometry = geom
        self.color = "b"
        img_occ, img_yel, _ = classify_board_image(im, "b", geom)
        m0, c0, _ = self._match_moves([], img_occ, img_yel)
        w1, _ = self._pick_unique_candidate(c0)
        if w1:
            self.moves = [w1, committed_move]
            return StepResult(
                status="OK",
                color="b",
                opp_move=w1,
                best_move=committed_move,
                from_xy=geom.sq_to_screen_xy(committed_move[:2], "b"),
                to_xy=geom.sq_to_screen_xy(committed_move[2:4], "b"),
                gesture=choose_gesture_mode(committed_move, self.move_mode),
            )
        return StepResult(
            status="AMBIGUOUS",
            color="b",
            details=f"m0={m0} c0={[(c[0], -c[1], c[3]) for c in c0[:3]]}",
        )

    def step(
        self,
        image_or_path: Image.Image | str | Path,
        movetime_ms: int = 150,
    ) -> StepResult:
        """Observe current board screenshot, detect opponent move, compute our reply."""
        im = (
            image_or_path.convert("RGB")
            if isinstance(image_or_path, Image.Image)
            else Image.open(image_or_path).convert("RGB")
        )
        geom = self.geometry or calibrate_board(im)
        self.geometry = geom
        img_occ, img_yel, geom = classify_board_image(im, self.color, geom)
        self.geometry = geom

        cur_mis, cands, _ = self._match_moves(self.moves, img_occ, img_yel)
        if cur_mis == 0:
            return StepResult(status="WAIT", color=self.color)

        opp_m, assumed = self._pick_unique_candidate(cands)
        if opp_m:
            new_moves = self.moves + [opp_m]
            if assumed:
                self.last_assumed_promo_idx = len(self.moves)
            analysis = self.engine.get_best_move(new_moves, movetime_ms)
            if analysis.bestmove:
                self.moves = new_moves + [analysis.bestmove]
            else:
                self.moves = new_moves
            return self._build_ok_result(analysis, opp_m, geom, assumed_promo=assumed)

        # Check if an earlier assumed queen promotion was actually an underpromotion
        if self.last_assumed_promo_idx is not None and self.last_assumed_promo_idx < len(self.moves):
            idx = self.last_assumed_promo_idx
            base_m = self.moves[idx]
            if len(base_m) == 5:
                for alt in ("n", "r", "b"):
                    alt_moves = list(self.moves)
                    alt_moves[idx] = base_m[:4] + alt
                    alt_mis, alt_cands, _ = self._match_moves(alt_moves, img_occ, img_yel)
                    if alt_mis == 0:
                        self.moves = alt_moves
                        return StepResult(status="WAIT", color=self.color)
                    alt_opp, _ = self._pick_unique_candidate(alt_cands)
                    if alt_opp:
                        self.moves = alt_moves + [alt_opp]
                        analysis = self.engine.get_best_move(self.moves, movetime_ms)
                        if analysis.bestmove:
                            self.moves.append(analysis.bestmove)
                        return self._build_ok_result(analysis, alt_opp, geom)

        # Check if our previous move failed to register on the phone!
        if self.moves:
            prev_mis, _, _ = self._match_moves(self.moves[:-1], img_occ, img_yel)
            if prev_mis == 0:
                last_m = self.moves[-1]
                return StepResult(
                    status="RETRY_LAST",
                    color=self.color,
                    best_move=last_m,
                    from_xy=geom.sq_to_screen_xy(last_m[:2], self.color),
                    to_xy=geom.sq_to_screen_xy(last_m[2:4], self.color),
                    promo_xy=(
                        geom.promotion_choice_screen_xy(last_m[2:4], last_m[4], self.color)
                        if len(last_m) == 5
                        else None
                    ),
                    gesture="tap",
                )

        return StepResult(
            status="AMBIGUOUS",
            color=self.color,
            details=f"CUR_MIS={cur_mis} CANDS={[(c[0], -c[1], c[3]) for c in cands[:4]]}",
        )

    def play_now(self, movetime_ms: int = 150) -> StepResult:
        """Compute and commit best move from current move list without image matching."""
        geom = self.geometry or BoardGeometry.default_for(REF_SCREEN_W, REF_SCREEN_H)
        analysis = self.engine.get_best_move(self.moves, movetime_ms)
        if analysis.bestmove:
            self.moves.append(analysis.bestmove)
        return self._build_ok_result(analysis, None, geom)


# ---------------------------------------------------------------------------
# CLI interface (compatible with agent-driven workflow & standalone inspection)
# ---------------------------------------------------------------------------

def _load_state(state_path: Path) -> Dict[str, object]:
    with state_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _save_state(state_path: Path, tracker: GameTracker) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    payload: Dict[str, object] = {
        "color": tracker.color,
        "moves": tracker.moves,
    }
    if tracker.geometry is not None:
        payload["geometry"] = tracker.geometry.to_dict()
    with state_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)


def _format_step_output(res: StepResult) -> str:
    parts = [f"STATUS={res.status}", f"COLOR={res.color}"]
    if res.opp_move is not None:
        parts.append(f"OPP={res.opp_move}")
    if res.score:
        parts.append(f"SCORE={res.score}")
    if res.pv:
        parts.append(f"PV={res.pv}")
    if res.best_move:
        parts.append(f"BEST={res.best_move}")
        if res.from_xy:
            parts.append(f"FROM={res.best_move[:2]}{res.from_xy}")
        if res.to_xy:
            parts.append(f"TO={res.best_move[2:4]}{res.to_xy}")
        if res.promo_xy:
            parts.append(f"PROMO={res.best_move[4]}{res.promo_xy}")
        parts.append(f"GESTURE={res.gesture}")
    if res.details:
        parts.append(res.details)
    return " ".join(parts)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Duolingo Chess vision + Stockfish CLI")
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE_FILE, help="State JSON path")
    parser.add_argument("--stockfish", type=str, default=None, help="Path to stockfish binary")
    parser.add_argument("--skill-level", type=int, default=20, help="Stockfish Skill Level (0-20)")
    parser.add_argument("--move-mode", choices=("hybrid", "tap", "drag"), default="hybrid")
    parser.add_argument("--screen-w", type=int, default=None, help="Device screen width in px")
    parser.add_argument("--screen-h", type=int, default=None, help="Device screen height in px")
    parser.add_argument("--board-y0", type=float, default=None, help="Manual board top Y in screen px")

    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sync1 = sub.add_parser("sync1", help="Calibrate, detect color, sync move 1")
    p_sync1.add_argument("image", type=Path)
    p_sync1.add_argument("movetime", type=int, nargs="?", default=150)

    p_b1 = sub.add_parser("sync_b1", help="Detect White move 1 and commit Black emergency reply")
    p_b1.add_argument("image", type=Path)
    p_b1.add_argument("my_move", type=str, nargs="?", default="e7e6")

    p_step = sub.add_parser("step", help="Match opponent move from screenshot and compute reply")
    p_step.add_argument("image", type=Path)
    p_step.add_argument("movetime", type=int, nargs="?", default=150)

    p_new = sub.add_parser("new", help="Initialize a fresh game state manually")
    p_new.add_argument("color", choices=("w", "b"))
    p_new.add_argument("moves", nargs="*")

    p_undo = sub.add_parser("undo", help="Undo last N plies in state file")
    p_undo.add_argument("count", type=int, nargs="?", default=1)

    p_play = sub.add_parser("play", help="Compute next best move from stored state")
    p_play.add_argument("movetime", type=int, nargs="?", default=150)

    p_cal = sub.add_parser("calibrate", help="Calibrate board geometry on a screenshot")
    p_cal.add_argument("image", type=Path)

    args = parser.parse_args(argv)

    if args.cmd == "calibrate":
        im = Image.open(args.image)
        geom = calibrate_board(
            im, screen_w=args.screen_w, screen_h=args.screen_h, y0_override=args.board_y0
        )
        color, counts, _ = detect_my_color(im, geom)
        print(json.dumps({"geometry": geom.to_dict(), "color": color, "counts": counts}, indent=2))
        return 0

    if args.cmd == "new":
        args.state.parent.mkdir(parents=True, exist_ok=True)
        state = {"color": args.color, "moves": list(args.moves)}
        args.state.write_text(json.dumps(state, indent=2), encoding="utf-8")
        print("NEW GAME", state)
        return 0

    if args.cmd == "undo":
        state = _load_state(args.state)
        n = max(0, int(args.count))
        if n > 0:
            state["moves"] = list(state.get("moves", []))[:-n]
        args.state.write_text(json.dumps(state, indent=2), encoding="utf-8")
        print("UNDONE", state)
        return 0

    with StockfishEngine(args.stockfish, skill_level=args.skill_level) as engine:
        if args.cmd == "sync1":
            tracker = GameTracker(engine, move_mode=args.move_mode)
            res = tracker.sync_opening(
                args.image,
                movetime_ms=args.movetime,
                screen_w=args.screen_w,
                screen_h=args.screen_h,
                y0_override=args.board_y0,
            )
            if res.status in ("OK", "WAIT", "GAME_OVER"):
                _save_state(args.state, tracker)
            print(_format_step_output(res))
            return 0 if res.status != "AMBIGUOUS" else 2

        if args.cmd == "sync_b1":
            tracker = GameTracker(engine, color="b", move_mode=args.move_mode)
            res = tracker.sync_black_move1(
                args.image,
                committed_move=args.my_move,
                screen_w=args.screen_w,
                screen_h=args.screen_h,
                y0_override=args.board_y0,
            )
            if res.status == "OK":
                _save_state(args.state, tracker)
            print(_format_step_output(res))
            return 0 if res.status == "OK" else 2

        state = _load_state(args.state)
        geom_data = state.get("geometry")
        geom = BoardGeometry.from_dict(geom_data) if isinstance(geom_data, dict) else None
        tracker = GameTracker(
            engine,
            color=str(state["color"]),
            moves=list(state.get("moves", [])),
            geometry=geom,
            move_mode=args.move_mode,
        )

        if args.cmd == "step":
            res = tracker.step(args.image, movetime_ms=args.movetime)
            if res.status in ("OK", "GAME_OVER"):
                _save_state(args.state, tracker)
            print(_format_step_output(res))
            return 0 if res.status != "AMBIGUOUS" else 2

        if args.cmd == "play":
            res = tracker.play_now(movetime_ms=args.movetime)
            if res.status in ("OK", "GAME_OVER"):
                _save_state(args.state, tracker)
            print(_format_step_output(res))
            return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
