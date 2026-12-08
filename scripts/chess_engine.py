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
from collections import deque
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
DEFAULT_TEMPLATES_FILE = Path.home() / ".cache" / "duolingo-chess" / "piece_templates.json"

# Built-in 16x16 normalized foreground silhouette templates for Duolingo Chess pieces
# (p, b, r, q, k derived directly from Duolingo iOS sprites; n refined further when
# `learn_piece_templates_from_startpos` runs on any standard starting board).
DEFAULT_PIECE_TEMPLATE_STRINGS: Dict[str, Tuple[str, ...]] = {
    "p": (
        "................",
        "................",
        ".......##.......",
        ".....######.....",
        ".....######.....",
        ".....######.....",
        ".....######.....",
        "......####......",
        ".....######.....",
        "....#######.....",
        "....########....",
        "...##########...",
        "...#########....",
        "....########....",
        ".....######.....",
        ".......##.......",
    ),
    "n": (
        "................",
        ".....###........",
        "....#######.....",
        "...#########....",
        "..###########...",
        "..###########...",
        "..###########...",
        "..######.####...",
        "......#######...",
        ".....########...",
        "....#########...",
        "...##########...",
        "...##########...",
        "....########....",
        ".....######.....",
        ".......##.......",
    ),
    "b": (
        "................",
        ".......##.......",
        ".......##.......",
        "......####......",
        ".....######.....",
        "....#######.....",
        "...##########...",
        "...##########...",
        "...##########...",
        "...##########...",
        "...##########...",
        "....########....",
        "....########....",
        ".....######.....",
        ".....######.....",
        ".......##.......",
    ),
    "r": (
        "................",
        "......####......",
        "...##########...",
        "...##########...",
        "...##########...",
        "..###########...",
        "..###########...",
        "...##########...",
        "...##########...",
        "....########....",
        "....########....",
        "...#########....",
        "...#########....",
        "....########....",
        ".....######.....",
        ".......##.......",
    ),
    "q": (
        "................",
        "....#.###.##....",
        "...##########...",
        "..############..",
        ".##############.",
        "..############..",
        "...##########...",
        "....########....",
        "....########....",
        "....#######.....",
        ".....######.....",
        "....#######.....",
        "....########....",
        "....#######.....",
        ".....######.....",
        ".......##.......",
    ),
    "k": (
        ".......##.......",
        "......####......",
        "....########....",
        "..############..",
        ".##############.",
        ".##############.",
        ".##############.",
        ".##############.",
        "..############..",
        "...##########...",
        "....########....",
        "....#######.....",
        "....########....",
        "....#######.....",
        ".....######.....",
        ".......##.......",
    ),
}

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
        """Return screen coordinates for Duolingo's horizontal pawn-promotion popover.

        Verified on Duolingo iOS (1170x2532): promoting on the top edge (rank 8 as
        White, rank 1 as Black) opens a ~4.55-square-wide rounded popover directly
        below the promotion square titled "兵升变" / "Promote", with four icons
        left-to-right: Q (-1.33*sq), R (-0.38*sq), B (+0.54*sq), N (+1.50*sq).
        """
        promo_offsets = {"q": -1.33, "r": -0.38, "b": 0.54, "n": 1.50}
        x_off = promo_offsets.get(promo_piece.lower(), -1.33)
        f = ord(to_sq[0]) - ord("a")
        r = int(to_sq[1]) - 1
        if my_color == "w":
            col = f
            base_row = 7 - r
        else:
            col = 7 - f
            base_row = r
        sq_cx = self.x0 + (col + 0.5) * self.sq
        # Clamp card center horizontally so the ~4.55-square popover stays inside the screen
        min_cx = self.x0 + 2.28 * self.sq
        max_cx = self.x0 + self.board_size - 2.28 * self.sq
        card_cx = max(min_cx, min(max_cx, sq_cx))
        ix = card_cx + x_off * self.sq
        # Popover icons sit ~2.51 squares below y0 (for top-edge promotions)
        if base_row <= 3:
            iy = self.y0 + 2.51 * self.sq
        else:
            iy = self.y0 + (8.0 - 2.51) * self.sq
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


def _median_rgb(cols: Sequence[Tuple[float, float, float]]) -> Tuple[float, float, float]:
    return (
        statistics.median(c[0] for c in cols),
        statistics.median(c[1] for c in cols),
        statistics.median(c[2] for c in cols),
    )


def _score_board_candidate(
    pix, w: int, h: int, x0: float, y0: float, board_size: float
) -> float:
    """Score how strongly region (x0, y0, board_size) matches an 8x8 checkerboard.

    Samples corner points inside each of the 64 squares (avoiding piece icons in
    the center) and rewards:
      1. High color separation between even and odd parity squares.
      2. Per-row checkerboard alternation across ALL 8 rows (rejects shifted
         candidates where a top/bottom row hangs off into uniform background,
         even on low-contrast light-mode puzzle boards).
      3. Tight color consistency within even squares and within odd squares
         (robustly trimming outlier highlighted squares).
      4. Corner-sampled top/bottom border verification and dual-parity outside
         shift rejection.
    """
    sq = board_size / 8.0
    if y0 < 8 or y0 + board_size >= h - 8 or sq < 20:
        return -1e9

    even_cols: List[Tuple[float, float, float]] = []
    odd_cols: List[Tuple[float, float, float]] = []
    row_even: List[List[Tuple[float, float, float]]] = [[] for _ in range(8)]
    row_odd: List[List[Tuple[float, float, float]]] = [[] for _ in range(8)]
    # Sample 4 inner corners (~14% inside each square) to avoid centered pieces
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
            med = _median_rgb(samples)
            if (row + col) % 2 == 0:
                even_cols.append(med)
                row_even[row].append(med)
            else:
                odd_cols.append(med)
                row_odd[row].append(med)

    even_med = _median_rgb(even_cols)
    odd_med = _median_rgb(odd_cols)
    sep = _rgb_dist(even_med, odd_med)
    if sep < 18.0:
        return -1e6

    # Every single row 0..7 must actually exhibit alternating checkerboard parity.
    row_err = 0.0
    bad_rows = 0
    for row in range(8):
        re_med = _median_rgb(row_even[row])
        ro_med = _median_rgb(row_odd[row])
        err = _rgb_dist(re_med, even_med) + _rgb_dist(ro_med, odd_med)
        row_err += err
        if _rgb_dist(re_med, ro_med) < sep * 0.55 or err > sep * 0.85:
            bad_rows += 1
    if bad_rows > 0:
        return -1e5 - bad_rows * 1000.0

    # Trimmed within-parity dispersion (ignore up to 4 highlighted squares per parity)
    even_d = sorted(_rgb_dist(c, even_med) for c in even_cols)[:28]
    odd_d = sorted(_rgb_dist(c, odd_med) for c in odd_cols)[:28]
    within = (sum(even_d) + sum(odd_d)) / float(len(even_d) + len(odd_d))

    # Corner-sampled top/bottom border verification (avoids pieces centered in rank 8/1)
    margin_in = max(2, int(round(sq * 0.08)))
    margin_out = max(3, int(round(sq * 0.12)))
    top_in_err = 0.0
    bot_in_err = 0.0
    top_out_even: List[Tuple[float, float, float]] = []
    top_out_odd: List[Tuple[float, float, float]] = []
    bot_out_even: List[Tuple[float, float, float]] = []
    bot_out_odd: List[Tuple[float, float, float]] = []
    y_ti = min(h - 1, max(0, int(round(y0 + margin_in))))
    y_bi = min(h - 1, max(0, int(round(y0 + board_size - margin_in))))
    y_to = min(h - 1, max(0, int(round(y0 - margin_out))))
    y_bo = min(h - 1, max(0, int(round(y0 + board_size + margin_out))))

    for col in range(8):
        cx = x0 + (col + 0.5) * sq
        xl = min(w - 1, max(0, int(round(cx - off))))
        xr = min(w - 1, max(0, int(round(cx + off))))
        exp_top = even_med if (0 + col) % 2 == 0 else odd_med
        exp_bot = even_med if (7 + col) % 2 == 0 else odd_med

        top_in_err += min(_rgb_dist(pix[xl, y_ti], exp_top), _rgb_dist(pix[xr, y_ti], exp_top))
        bot_in_err += min(_rgb_dist(pix[xl, y_bi], exp_bot), _rgb_dist(pix[xr, y_bi], exp_bot))

        p_to = _median_rgb((pix[xl, y_to], pix[xr, y_to]))
        p_bo = _median_rgb((pix[xl, y_bo], pix[xr, y_bo]))
        if (1 + col) % 2 == 0:
            top_out_even.append(p_to)
        else:
            top_out_odd.append(p_to)
        if (6 + col) % 2 == 0:
            bot_out_even.append(p_bo)
        else:
            bot_out_odd.append(p_bo)

    border_in_avg = (top_in_err + bot_in_err) / 16.0
    # Reject shifted candidates only when the outside strip ALSO alternates between
    # BOTH parities (uniform light/dark page background matches at most one parity).
    shift_penalty = 0.0
    out_thresh = min(25.0, sep * 0.45)
    if (
        _rgb_dist(_median_rgb(top_out_even), even_med) < out_thresh
        and _rgb_dist(_median_rgb(top_out_odd), odd_med) < out_thresh
    ):
        shift_penalty += 150.0
    if (
        _rgb_dist(_median_rgb(bot_out_even), even_med) < out_thresh
        and _rgb_dist(_median_rgb(bot_out_odd), odd_med) < out_thresh
    ):
        shift_penalty += 150.0

    # Mild prior near Duolingo's typical vertical placement (~33% of height)
    expected_y0 = h * REF_Y0_RATIO
    prior_penalty = abs(y0 - expected_y0) / float(h) * 10.0

    return (
        sep * 1.4
        - within * 2.5
        - (row_err / 8.0) * 1.0
        - border_in_avg * 0.8
        - shift_penalty
        - prior_penalty
    )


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

    # Coarse scan over portrait board zone [14%..48% of height] (covers both match & puzzle)
    y_min = max(12, int(h * 0.14))
    y_max = min(h - int(board_size) - 12, int(h * 0.48))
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
    # Sample square corners (not centers) so tall pieces in rank 8/1 do not skew edge gradient
    off = max(2, int(round(sq * 0.36)))
    xs: List[int] = []
    for c in range(8):
        cx = x0 + (c + 0.5) * sq
        xs.append(min(w - 1, max(0, int(round(cx - off)))))
        xs.append(min(w - 1, max(0, int(round(cx + off)))))
    for y in range(max(2, approx_y0 - search_r), min(h - 3, approx_y0 + search_r) + 1):
        grad = 0.0
        for px in xs:
            above = pix[px, y - 2]
            below = pix[px, y + 2]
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


# ---------------------------------------------------------------------------
# Piece-type silhouette classification & arbitrary-position FEN recognition
# ---------------------------------------------------------------------------

def _template_strings_to_vec(rows: Sequence[str]) -> List[float]:
    return [1.0 if ch == "#" else 0.0 for row in rows for ch in row]


def default_piece_templates() -> Dict[str, List[float]]:
    return {pt: _template_strings_to_vec(rows) for pt, rows in DEFAULT_PIECE_TEMPLATE_STRINGS.items()}


def load_piece_templates(path: Optional[Path] = None) -> Dict[str, List[float]]:
    """Load cached user-calibrated 16x16 templates merged over built-in defaults."""
    templates = default_piece_templates()
    target = path or DEFAULT_TEMPLATES_FILE
    if target.is_file():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            raw = data.get("templates", data) if isinstance(data, dict) else {}
            if isinstance(raw, dict):
                for pt in ("p", "n", "b", "r", "q", "k"):
                    vec = raw.get(pt)
                    if isinstance(vec, list) and len(vec) == 256:
                        templates[pt] = [float(v) for v in vec]
        except Exception:
            pass
    return templates


def save_piece_templates(
    templates: Dict[str, Sequence[float]], path: Optional[Path] = None
) -> Path:
    target = path or DEFAULT_TEMPLATES_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "grid_size": 16,
        "templates": {
            pt: [round(float(v), 4) for v in templates[pt]]
            for pt in ("p", "n", "b", "r", "q", "k")
            if pt in templates and len(templates[pt]) == 256
        },
    }
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return target


def extract_piece_silhouette(
    image: Image.Image,
    geometry: BoardGeometry,
    row: int,
    col: int,
    grid_size: int = 16,
) -> List[float]:
    """Extract a resolution- & theme-invariant 16x16 foreground mask for one square.

    Uses per-square corner background estimation and exterior-border BFS flood-fill
    so hollow white piece outlines become solid silhouettes while concave features
    (rook battlements, queen crown, bishop diagonal notch, knight throat) remain crisp.
    """
    im = image.convert("RGB") if image.mode != "RGB" else image
    pix = im.load()
    w, h = im.size
    sq = geometry.sq
    cx = geometry.x0 + (col + 0.5) * sq
    cy = geometry.y0 + (row + 0.5) * sq

    c_off = sq * 0.43
    corners = []
    for dx in (-c_off, c_off):
        for dy in (-c_off, c_off):
            px = min(w - 1, max(0, int(round(cx + dx))))
            py = min(h - 1, max(0, int(round(cy + dy))))
            corners.append(pix[px, py])
    bg = _median_rgb(corners)

    sample_n = grid_size * 3  # 48x48 oversampled grid -> 3x3 average per cell
    edge = [[0] * sample_n for _ in range(sample_n)]
    thresh = 24.0
    for iy in range(sample_n):
        py = min(h - 1, max(0, int(round(cy + (-0.46 + 0.92 * iy / (sample_n - 1)) * sq))))
        for ix in range(sample_n):
            px = min(w - 1, max(0, int(round(cx + (-0.46 + 0.92 * ix / (sample_n - 1)) * sq))))
            r, g, b = pix[px, py]
            if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) > thresh:
                edge[iy][ix] = 1

    ext = [[False] * sample_n for _ in range(sample_n)]
    q: deque[Tuple[int, int]] = deque()
    for i in range(sample_n):
        for r0, c0 in ((0, i), (sample_n - 1, i), (i, 0), (i, sample_n - 1)):
            if edge[r0][c0] == 0 and not ext[r0][c0]:
                ext[r0][c0] = True
                q.append((r0, c0))
    while q:
        r0, c0 = q.popleft()
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nr, nc = r0 + dr, c0 + dc
            if 0 <= nr < sample_n and 0 <= nc < sample_n and not ext[nr][nc] and edge[nr][nc] == 0:
                ext[nr][nc] = True
                q.append((nr, nc))

    fg = [[0 if ext[iy][ix] else 1 for ix in range(sample_n)] for iy in range(sample_n)]
    out: List[float] = []
    block = sample_n // grid_size
    denom = float(block * block)
    for gy in range(grid_size):
        for gx in range(grid_size):
            cnt = 0
            for dy in range(block):
                row_fg = fg[gy * block + dy]
                for dx in range(block):
                    cnt += row_fg[gx * block + dx]
            out.append(cnt / denom)
    return out


def _soft_iou(a: Sequence[float], b: Sequence[float]) -> float:
    inter = 0.0
    union = 0.0
    for x, y in zip(a, b):
        inter += x if x < y else y
        union += x if x > y else y
    return inter / union if union > 1e-6 else 0.0


def learn_piece_templates_from_startpos(
    image_or_path: Image.Image | str | Path,
    geometry: Optional[BoardGeometry] = None,
    my_color: Optional[str] = None,
    save_path: Optional[Path] = DEFAULT_TEMPLATES_FILE,
) -> Dict[str, List[float]]:
    """Learn exact 16x16 piece templates from a standard starting-position board."""
    im = (
        image_or_path.convert("RGB")
        if isinstance(image_or_path, Image.Image)
        else Image.open(image_or_path).convert("RGB")
    )
    geom = geometry or calibrate_board(im)
    color = my_color
    if color is None:
        color, _, geom = detect_my_color(im, geom)

    start_map = {
        "a1": "r", "b1": "n", "c1": "b", "d1": "q", "e1": "k", "f1": "b", "g1": "n", "h1": "r",
        "a8": "r", "b8": "n", "c8": "b", "d8": "q", "e8": "k", "f8": "b", "g8": "n", "h8": "r",
        "a2": "p", "c2": "p", "e2": "p", "h2": "p",
        "a7": "p", "c7": "p", "e7": "p", "h7": "p",
    }
    grouped: Dict[str, List[List[float]]] = {pt: [] for pt in ("p", "n", "b", "r", "q", "k")}
    for sq_name, pt in start_map.items():
        f = ord(sq_name[0]) - ord("a")
        r = int(sq_name[1]) - 1
        if color == "w":
            col, row = f, 7 - r
        else:
            col, row = 7 - f, r
        grouped[pt].append(extract_piece_silhouette(im, geom, row, col))

    templates: Dict[str, List[float]] = {}
    for pt, vecs in grouped.items():
        templates[pt] = [sum(v[i] for v in vecs) / float(len(vecs)) for i in range(256)]

    # Reject degenerate/identical templates (e.g. uniform blobs) before overwriting cache
    pts = ("p", "n", "b", "r", "q", "k")
    max_cross_iou = max(
        _soft_iou(templates[pts[i]], templates[pts[j]])
        for i in range(len(pts))
        for j in range(i + 1, len(pts))
    )
    if save_path is not None and max_cross_iou < 0.94:
        save_piece_templates(templates, save_path)
    return templates


def is_king_in_check(board_pieces: Dict[str, str], king_color: str) -> bool:
    """Return True if the king of `king_color` ('w' or 'b') is attacked."""
    king_ch = "K" if king_color == "w" else "k"
    king_sq = None
    for sq_name, ch in board_pieces.items():
        if ch == king_ch:
            king_sq = sq_name
            break
    if king_sq is None:
        return True

    kf = ord(king_sq[0]) - ord("a")
    kr = int(king_sq[1]) - 1
    opp_is_white = king_color == "b"

    def piece_at(f: int, r: int) -> str:
        if 0 <= f < 8 and 0 <= r < 8:
            return board_pieces.get(chr(ord("a") + f) + str(r + 1), ".")
        return ""

    # Enemy pawns
    pawn_ch = "P" if opp_is_white else "p"
    pawn_dr = -1 if opp_is_white else 1
    for df in (-1, 1):
        if piece_at(kf + df, kr + pawn_dr) == pawn_ch:
            return True

    # Enemy knights
    knight_ch = "N" if opp_is_white else "n"
    for df, dr in ((-2, -1), (-2, 1), (-1, -2), (-1, 2), (1, -2), (1, 2), (2, -1), (2, 1)):
        if piece_at(kf + df, kr + dr) == knight_ch:
            return True

    # Enemy king
    opp_king_ch = "K" if opp_is_white else "k"
    for df in (-1, 0, 1):
        for dr in (-1, 0, 1):
            if (df or dr) and piece_at(kf + df, kr + dr) == opp_king_ch:
                return True

    # Sliding pieces: rook/queen on orthogonal rays, bishop/queen on diagonal rays
    rook_q = ("R", "Q") if opp_is_white else ("r", "q")
    bishop_q = ("B", "Q") if opp_is_white else ("b", "q")
    for dirs, attackers in (
        (((1, 0), (-1, 0), (0, 1), (0, -1)), rook_q),
        (((1, 1), (1, -1), (-1, 1), (-1, -1)), bishop_q),
    ):
        for df, dr in dirs:
            f, r = kf + df, kr + dr
            while 0 <= f < 8 and 0 <= r < 8:
                ch = piece_at(f, r)
                if ch != ".":
                    if ch in attackers:
                        return True
                    break
                f += df
                r += dr
    return False


def infer_castling_rights(board_pieces: Dict[str, str]) -> str:
    """Infer plausible castling rights from kings/rooks sitting on home squares."""
    rights = ""
    if board_pieces.get("e1") == "K":
        if board_pieces.get("h1") == "R":
            rights += "K"
        if board_pieces.get("a1") == "R":
            rights += "Q"
    if board_pieces.get("e8") == "k":
        if board_pieces.get("h8") == "r":
            rights += "k"
        if board_pieces.get("a8") == "r":
            rights += "q"
    return rights or "-"


def board_pieces_to_fen(
    board_pieces: Dict[str, str],
    side_to_move: str = "w",
    castling: Optional[str] = None,
) -> str:
    """Serialize a 64-square piece dict ('P','n','.',...) into a standard FEN string."""
    rank_strs: List[str] = []
    for r in range(8, 0, -1):
        empty = 0
        parts: List[str] = []
        for f in "abcdefgh":
            ch = board_pieces.get(f + str(r), ".")
            if ch == ".":
                empty += 1
            else:
                if empty:
                    parts.append(str(empty))
                    empty = 0
                parts.append(ch)
        if empty:
            parts.append(str(empty))
        rank_strs.append("".join(parts))
    c_str = castling if castling is not None else infer_castling_rights(board_pieces)
    return f"{'/'.join(rank_strs)} {side_to_move} {c_str} - 0 1"


@dataclass
class BoardRecognitionResult:
    fen: str
    color: str
    geometry: BoardGeometry
    pieces: Dict[str, str]
    min_confidence: float
    avg_confidence: float
    is_valid: bool
    details: str = ""


def _assign_pieces_for_orientation(
    screen_occ: Dict[Tuple[int, int], str],
    screen_scores: Dict[Tuple[int, int], Dict[str, float]],
    my_color: str,
) -> Tuple[Dict[str, str], float, float, bool, str]:
    """Assign exact piece types with global chess constraints for one orientation."""
    pieces: Dict[str, str] = {f + str(r): "." for f in "abcdefgh" for r in range(1, 9)}
    sq_scores: Dict[str, Dict[str, float]] = {}
    by_color: Dict[str, List[str]] = {"w": [], "b": []}

    for (row, col), side in screen_occ.items():
        if side == ".":
            continue
        sq_name = colrow_to_sq(col, row, my_color)
        by_color[side].append(sq_name)
        sq_scores[sq_name] = dict(screen_scores[(row, col)])

    if not by_color["w"] or not by_color["b"]:
        return pieces, 0.0, 0.0, False, "missing pieces for one side"

    confidences: List[float] = []
    for side in ("w", "b"):
        sqs = by_color[side]
        # Exactly one king per side: choose the square with highest margin for 'k'
        # over its best non-king alternative (strongly prefers real king silhouettes).
        best_king_sq = max(
            sqs,
            key=lambda s: sq_scores[s]["k"]
            - max(sq_scores[s][pt] for pt in ("p", "n", "b", "r", "q")),
        )
        pieces[best_king_sq] = "K" if side == "w" else "k"
        confidences.append(sq_scores[best_king_sq]["k"])

        for s in sqs:
            if s == best_king_sq:
                continue
            rank = int(s[1])
            allowed = ("n", "b", "r", "q") if rank in (1, 8) else ("p", "n", "b", "r", "q")
            best_pt = max(allowed, key=lambda pt: sq_scores[s][pt])
            pieces[s] = best_pt.upper() if side == "w" else best_pt
            confidences.append(sq_scores[s][best_pt])

    opp_color = "b" if my_color == "w" else "w"
    opp_in_check = is_king_in_check(pieces, opp_color)
    min_conf = min(confidences) if confidences else 0.0
    avg_conf = sum(confidences) / float(len(confidences)) if confidences else 0.0
    if opp_in_check:
        return pieces, min_conf, avg_conf, False, f"non-moving king ({opp_color}) already in check"
    return pieces, min_conf, avg_conf, True, ""


def recognize_board_fen(
    image_or_path: Image.Image | str | Path,
    *,
    geometry: Optional[BoardGeometry] = None,
    my_color: Optional[str] = None,
    engine: Optional["StockfishEngine"] = None,
    templates: Optional[Dict[str, Sequence[float]]] = None,
    screen_w: Optional[int] = None,
    screen_h: Optional[int] = None,
    y0_override: Optional[float] = None,
) -> BoardRecognitionResult:
    """Recognize an arbitrary chess position (FEN) and player orientation from a screenshot."""
    im = (
        image_or_path.convert("RGB")
        if isinstance(image_or_path, Image.Image)
        else Image.open(image_or_path).convert("RGB")
    )
    geom = geometry or calibrate_board(
        im, screen_w=screen_w, screen_h=screen_h, y0_override=y0_override
    )
    occ_w, _, geom = classify_board_image(im, "w", geom)
    tmpl = templates if templates is not None else load_piece_templates()

    screen_occ: Dict[Tuple[int, int], str] = {}
    screen_scores: Dict[Tuple[int, int], Dict[str, float]] = {}
    w_rows: List[int] = []
    b_rows: List[int] = []

    for row in range(8):
        for col in range(8):
            sq_w = colrow_to_sq(col, row, "w")
            side = occ_w[sq_w]
            screen_occ[(row, col)] = side
            if side != ".":
                vec = extract_piece_silhouette(im, geom, row, col)
                screen_scores[(row, col)] = {
                    pt: _soft_iou(vec, tmpl[pt]) for pt in ("p", "n", "b", "r", "q", "k")
                }
                if side == "w":
                    w_rows.append(row)
                else:
                    b_rows.append(row)

    orientations = (my_color,) if my_color in ("w", "b") else ("w", "b")
    candidates: List[Tuple[float, BoardRecognitionResult]] = []

    # Vertical center-of-mass bias: player's pieces tend to sit closer to bottom (row 7)
    w_avg_row = sum(w_rows) / float(len(w_rows)) if w_rows else 3.5
    b_avg_row = sum(b_rows) / float(len(b_rows)) if b_rows else 3.5
    bottom_bias_w = w_avg_row - b_avg_row  # positive => white sits lower on screen

    for orient in orientations:
        pieces, min_c, avg_c, valid, detail = _assign_pieces_for_orientation(
            screen_occ, screen_scores, orient
        )
        fen = board_pieces_to_fen(pieces, side_to_move=orient)
        if valid and engine is not None:
            try:
                _, legal = engine.get_fen_and_legal([], start_fen=fen)
                if not legal:
                    valid = False
                    detail = "no legal moves for side to move"
            except Exception as exc:
                valid = False
                detail = f"stockfish validation failed: {exc}"

        bias = bottom_bias_w if orient == "w" else -bottom_bias_w
        # Bonus if the moving side has a pawn on screen row 1 (its 7th rank, ready to promote)
        promo_pawn = "P" if orient == "w" else "p"
        promo_rank = "7" if orient == "w" else "2"
        has_promo_pawn = any(pieces.get(f + promo_rank) == promo_pawn for f in "abcdefgh")
        promo_bonus = 2.0 if has_promo_pawn else 0.0
        # Mild White-at-bottom prior (+1.5) prevents near-tied endgames (e.g. all pieces
        # clustered near the top promotion edge) from accidentally flipping to Black.
        white_prior = 1.5 if orient == "w" else 0.0
        # Prefer valid orientation overwhelmingly; tie-break by bottom center-of-mass, promo rank & confidence
        rank_score = (100.0 if valid else 0.0) + bias * 2.0 + promo_bonus + white_prior + avg_c * 5.0
        candidates.append(
            (
                rank_score,
                BoardRecognitionResult(
                    fen=fen,
                    color=orient,
                    geometry=geom,
                    pieces=pieces,
                    min_confidence=min_c,
                    avg_confidence=avg_c,
                    is_valid=valid,
                    details=detail,
                ),
            )
        )

    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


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
    def _pos_cmd(moves: Sequence[str], start_fen: Optional[str] = None) -> str:
        base = f"position fen {start_fen}" if start_fen else "position startpos"
        return base + (f" moves {' '.join(moves)}" if moves else "")

    def get_fen_and_legal(
        self, moves: Sequence[str], start_fen: Optional[str] = None
    ) -> Tuple[str, List[str]]:
        self.stop_ponder()
        with self._lock:
            self._ensure_alive()
            self._send(self._pos_cmd(moves, start_fen=start_fen))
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
        self,
        base_moves: Sequence[str],
        candidate_moves: Sequence[str],
        start_fen: Optional[str] = None,
    ) -> List[str]:
        if not candidate_moves:
            return []
        self.stop_ponder()
        prefix = self._pos_cmd(base_moves, start_fen=start_fen)
        with self._lock:
            self._ensure_alive()
            for m in candidate_moves:
                cmd = f"{prefix} {m}" if base_moves else f"{prefix} moves {m}"
                self._send(cmd)
                self._send("d")
            self._send("isready")
            lines = self._read_until("readyok")
        return [line[5:].strip() for line in lines if line.startswith("Fen: ")]

    def _search_locked(
        self,
        moves: Sequence[str],
        movetime_ms: int,
        start_fen: Optional[str] = None,
    ) -> MoveAnalysis:
        self._ensure_alive()
        self._send(self._pos_cmd(moves, start_fen=start_fen))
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

    def get_best_move(
        self,
        moves: Sequence[str],
        movetime_ms: int = 150,
        start_fen: Optional[str] = None,
    ) -> MoveAnalysis:
        key = (start_fen or "startpos",) + tuple(moves)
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
            return self._search_locked(moves, movetime_ms, start_fen=start_fen)

    def start_ponder(
        self,
        moves_after_ours: Sequence[str],
        expected_opp_move: str,
        movetime_ms: int = 400,
        start_fen: Optional[str] = None,
    ) -> None:
        """Precompute our response to `expected_opp_move` in a background thread."""
        if not expected_opp_move or expected_opp_move == "(none)":
            return
        self.stop_ponder()
        target_moves = tuple(moves_after_ours) + (expected_opp_move,)
        cache_key = (start_fen or "startpos",) + target_moves
        self._ponder_cancel.clear()

        def _worker() -> None:
            if self._ponder_cancel.is_set():
                return
            with self._lock:
                if self._ponder_cancel.is_set():
                    return
                try:
                    res = self._search_locked(target_moves, movetime_ms, start_fen=start_fen)
                    if not self._ponder_cancel.is_set() and res.bestmove:
                        self._ponder_cache[cache_key] = res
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
    - Retries, promotions, castling, and long slides (>= 2 squares for Q/R/B)
      use double-tap (`phone_batch`) to eliminate mid-drag drops.
    - Single-square moves to the 8 adjacent squares (Chebyshev distance == 1),
      knight jumps (1x2 / 2x1, which have no legal intermediate drop squares),
      and initial 2-square pawn pushes from rank 2/7 use fast `drag`.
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
    if df == 2 and dr == 0 and (from_piece_is_king or uci_move in ("e1g1", "e1c1", "e8g8", "e8c8")):
        return "tap"
    # Adjacent 1-square moves (8 surrounding squares) cannot drop on an intermediate square
    if cheb == 1:
        return "drag"
    # Knight jumps (L-shape) have no legal intermediate drop squares
    if (df, dr) in ((1, 2), (2, 1)):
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
    """Stateful single-game (or puzzle) tracker combining vision matching with StockfishEngine."""

    def __init__(
        self,
        engine: StockfishEngine,
        color: str = "w",
        moves: Optional[List[str]] = None,
        geometry: Optional[BoardGeometry] = None,
        move_mode: str = "hybrid",
        start_fen: Optional[str] = None,
    ) -> None:
        self.engine = engine
        self.color = color
        self.moves: List[str] = list(moves or [])
        self.geometry = geometry
        self.move_mode = move_mode
        self.start_fen = start_fen
        self.last_assumed_promo_idx: Optional[int] = None

    def _match_moves(
        self,
        moves_list: Sequence[str],
        img_occ: Dict[str, str],
        img_yel: Dict[str, int],
    ) -> Tuple[int, List[Tuple[int, int, int, str, str]], str]:
        fen, legal = self.engine.get_fen_and_legal(moves_list, start_fen=self.start_fen)
        cur_occ = fen_to_board(fen)
        cur_mis = sum(1 for sq in cur_occ if cur_occ[sq] != img_occ[sq])
        if cur_mis == 0:
            return 0, [], fen

        fens = self.engine.get_fens_after_moves(moves_list, legal, start_fen=self.start_fen)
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

    @staticmethod
    def _match_startpos_2ply(
        img_occ: Dict[str, str],
        img_yel: Dict[str, int],
    ) -> Tuple[List[Tuple[int, int, str, str]], List[Tuple[int, str]]]:
        """Pure-Python fast matcher for all 20 1-ply White moves and 400 2-ply (w1, b1) openings."""
        base_occ = fen_to_board("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1")
        white_1st = [
            f"{f}2{f}{r}" for f in "abcdefgh" for r in ("3", "4")
        ] + ["b1a3", "b1c3", "g1f3", "g1h3"]
        black_1st = [
            f"{f}7{f}{r}" for f in "abcdefgh" for r in ("6", "5")
        ] + ["b8a6", "b8c6", "g8f6", "g8h6"]

        one_ply_exact: List[Tuple[int, str]] = []
        two_ply_best: List[Tuple[int, int, str, str]] = []

        for w1 in white_1st:
            occ1 = dict(base_occ)
            occ1[w1[:2]] = "."
            occ1[w1[2:4]] = "w"
            mis1 = sum(1 for sq in occ1 if occ1[sq] != img_occ[sq])
            if mis1 == 0:
                one_ply_exact.append((-img_yel.get(w1[2:4], 0), w1))

            for b1 in black_1st:
                occ2 = dict(occ1)
                occ2[b1[:2]] = "."
                occ2[b1[2:4]] = "b"
                mis2 = sum(1 for sq in occ2 if occ2[sq] != img_occ[sq])
                if mis2 <= 3:
                    yel_score = -(img_yel.get(b1[2:4], 0) + img_yel.get(w1[2:4], 0))
                    two_ply_best.append((mis2, yel_score, w1, b1))

        one_ply_exact.sort()
        two_ply_best.sort()
        return two_ply_best, one_ply_exact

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
                if not DEFAULT_TEMPLATES_FILE.is_file():
                    try:
                        learn_piece_templates_from_startpos(im, geom, "w")
                    except Exception:
                        pass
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

            # General opening fallback: user may have manually played any legal 1st White move
            two_ply, one_ply = self._match_startpos_2ply(img_occ, img_yel)
            if len(one_ply) == 1:
                w1 = one_ply[0][1]
                self.moves = [w1]
                return StepResult(status="WAIT", color="w", details=f"MOVES={w1}")
            exact_2 = [item for item in two_ply if item[0] == 0]
            if len(exact_2) == 1:
                _, _, w1, b1 = exact_2[0]
                analysis = self.engine.get_best_move([w1, b1], movetime_ms)
                self.moves = [w1, b1] + ([analysis.bestmove] if analysis.bestmove else [])
                return self._build_ok_result(analysis, f"{w1},{b1}", geom)

            return StepResult(
                status="AMBIGUOUS",
                color="w",
                details=f"m0={m0} m1={m1} color_counts={color_counts} c1={[(c[0], -c[1], c[3]) for c in c1[:3]]}",
            )

        # We are Black
        m0, c0, _ = self._match_moves([], img_occ, img_yel)
        if m0 == 0:
            if not DEFAULT_TEMPLATES_FILE.is_file():
                try:
                    learn_piece_templates_from_startpos(im, geom, "b")
                except Exception:
                    pass
            self.moves = []
            return StepResult(status="WAIT", color="b", details="MOVES=")

        opp_m, assumed = self._pick_unique_candidate(c0)
        if opp_m:
            analysis = self.engine.get_best_move([opp_m], movetime_ms)
            self.moves = [opp_m] + ([analysis.bestmove] if analysis.bestmove else [])
            return self._build_ok_result(analysis, opp_m, geom, assumed_promo=assumed)

        # General 2-ply / 3-ply opening sync (handles any manual Black move 1, not just e6/d5)
        two_ply, _ = self._match_startpos_2ply(img_occ, img_yel)
        exact_2 = [item for item in two_ply if item[0] == 0]
        if len(exact_2) == 1:
            _, _, w1, b1 = exact_2[0]
            self.moves = [w1, b1]
            return StepResult(status="WAIT", color="b", details=f"MOVES={w1} {b1}")

        # Check if White already played move 2 (3-ply position) after a candidate (w1, b1)
        three_ply_hits: List[Tuple[int, int, str, str, str, str, bool]] = []
        for _, _, w1, b1 in two_ply[:16]:
            m2, c2, _ = self._match_moves([w1, b1], img_occ, img_yel)
            if m2 == 0:
                self.moves = [w1, b1]
                return StepResult(status="WAIT", color="b", details=f"MOVES={w1} {b1}")
            w2, assumed2 = self._pick_unique_candidate(c2)
            if w2:
                m_fen = c2[0][4]
                board_key = " ".join(m_fen.split()[:3])  # piece placement + turn + castling
                yel_rank = -(img_yel.get(w2[2:4], 0) + img_yel.get(w2[:2], 0))
                three_ply_hits.append((yel_rank, 0, board_key, w1, b1, w2, assumed2))
        if three_ply_hits:
            three_ply_hits.sort()
            distinct_boards = {h[2] for h in three_ply_hits}
            if len(distinct_boards) == 1:
                _, _, _, w1, b1, w2, assumed2 = three_ply_hits[0]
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

    def sync_puzzle(
        self,
        image_or_path: Image.Image | str | Path,
        movetime_ms: int = 500,
        *,
        fen_override: Optional[str] = None,
        color_override: Optional[str] = None,
        screen_w: Optional[int] = None,
        screen_h: Optional[int] = None,
        y0_override: Optional[float] = None,
        templates: Optional[Dict[str, Sequence[float]]] = None,
        min_confidence: float = 0.55,
    ) -> StepResult:
        """Calibrate an arbitrary puzzle board, recognize its FEN, and compute move 1.

        Move count is never hardcoded: Stockfish solves the position generically
        (mate-in-N or tactical win) and subsequent replies are matched by `step()`.
        """
        im = (
            image_or_path.convert("RGB")
            if isinstance(image_or_path, Image.Image)
            else Image.open(image_or_path).convert("RGB")
        )
        geom = self.geometry or calibrate_board(
            im, screen_w=screen_w, screen_h=screen_h, y0_override=y0_override
        )
        self.geometry = geom

        if fen_override:
            fen = fen_override.strip()
            parts = fen.split()
            turn = parts[1] if len(parts) >= 2 and parts[1] in ("w", "b") else "w"
            my_color = color_override or turn
            self.color = my_color
            self.start_fen = fen
            self.moves = []
            # Verify board occupancy roughly matches the supplied FEN
            img_occ, _, geom = classify_board_image(im, my_color, geom)
            self.geometry = geom
            fen_occ = fen_to_board(fen)
            mis = sum(1 for sq in fen_occ if fen_occ[sq] != img_occ[sq])
            if mis > 2:
                return StepResult(
                    status="AMBIGUOUS",
                    color=my_color,
                    details=f"fen_override occupancy mismatch ({mis} squares) fen={fen}",
                )
            analysis = self.engine.get_best_move([], movetime_ms, start_fen=fen)
            if analysis.bestmove:
                self.moves = [analysis.bestmove]
            res = self._build_ok_result(analysis, None, geom)
            res.details = f"FEN={fen}"
            return res

        rec = recognize_board_fen(
            im,
            geometry=geom,
            my_color=color_override,
            engine=self.engine,
            templates=templates,
            screen_w=screen_w,
            screen_h=screen_h,
            y0_override=y0_override,
        )
        self.geometry = rec.geometry
        self.color = rec.color
        if not rec.is_valid or rec.min_confidence < min_confidence:
            return StepResult(
                status="AMBIGUOUS",
                color=rec.color,
                details=(
                    f"puzzle_recognition_failed valid={rec.is_valid} "
                    f"min_conf={rec.min_confidence:.3f} avg_conf={rec.avg_confidence:.3f} "
                    f"fen='{rec.fen}' {rec.details}"
                ).strip(),
            )

        self.start_fen = rec.fen
        self.moves = []
        analysis = self.engine.get_best_move([], movetime_ms, start_fen=rec.fen)
        if analysis.bestmove:
            self.moves = [analysis.bestmove]
        res = self._build_ok_result(analysis, None, rec.geometry)
        res.details = f"FEN={rec.fen} CONF={rec.min_confidence:.2f}/{rec.avg_confidence:.2f}"
        return res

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
            analysis = self.engine.get_best_move(new_moves, movetime_ms, start_fen=self.start_fen)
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
                        analysis = self.engine.get_best_move(
                            self.moves, movetime_ms, start_fen=self.start_fen
                        )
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

    def recover_from_board(
        self,
        image_or_path: Image.Image | str | Path,
        movetime_ms: int = 150,
    ) -> StepResult:
        """Self-heal from a desynced/ambiguous board state so play continues without aborting.

        Strategy:
          1. Try rewinding 1..4 recent plies (catches mid-animation slips or missed moves).
          2. Fall back to full visual FEN recognition (`recognize_board_fen`) from the live
             board screenshot, resetting `start_fen` and computing the best move immediately.
        """
        im = (
            image_or_path.convert("RGB")
            if isinstance(image_or_path, Image.Image)
            else Image.open(image_or_path).convert("RGB")
        )
        geom = self.geometry or calibrate_board(im)
        self.geometry = geom
        img_occ, img_yel, geom = classify_board_image(im, self.color, geom)
        self.geometry = geom

        # 1) Rewind 1..4 plies to repair brief animation slips (e.g. b7b6 -> b7b5)
        max_rewind = min(4, len(self.moves))
        for k in range(1, max_rewind + 1):
            prefix = self.moves[:-k]
            fen_p, _ = self.engine.get_fen_and_legal(prefix, start_fen=self.start_fen)
            turn_p = fen_p.split()[1]
            mis_p, cands_p, _ = self._match_moves(prefix, img_occ, img_yel)
            if mis_p == 0:
                self.moves = list(prefix)
                if turn_p == self.color:
                    analysis = self.engine.get_best_move(self.moves, movetime_ms, start_fen=self.start_fen)
                    if analysis.bestmove:
                        self.moves.append(analysis.bestmove)
                    res = self._build_ok_result(analysis, f"rewind-{k}", geom)
                    res.details = f"RECOVERED_REWIND={k}"
                    return res
                return StepResult(status="WAIT", color=self.color, details=f"RECOVERED_REWIND={k}")

            cand_m, assumed = self._pick_unique_candidate(cands_p)
            if cand_m:
                new_prefix = list(prefix) + [cand_m]
                fen_next, _ = self.engine.get_fen_and_legal(new_prefix, start_fen=self.start_fen)
                turn_next = fen_next.split()[1]
                self.moves = new_prefix
                if turn_next == self.color:
                    analysis = self.engine.get_best_move(self.moves, movetime_ms, start_fen=self.start_fen)
                    if analysis.bestmove:
                        self.moves.append(analysis.bestmove)
                    res = self._build_ok_result(analysis, cand_m, geom, assumed_promo=assumed)
                    res.details = f"RECOVERED_REWIND={k}+1"
                    return res
                return StepResult(status="WAIT", color=self.color, details=f"RECOVERED_REWIND={k}+1")

        # 2) Full visual FEN re-sync from live screenshot
        rec = recognize_board_fen(
            im,
            geometry=geom,
            my_color=self.color,
            engine=self.engine,
        )
        self.geometry = rec.geometry
        if rec.is_valid:
            self.start_fen = rec.fen
            self.moves = []
            self.last_assumed_promo_idx = None
            analysis = self.engine.get_best_move([], movetime_ms, start_fen=rec.fen)
            if analysis.bestmove:
                self.moves = [analysis.bestmove]
            res = self._build_ok_result(analysis, "fen-resync", rec.geometry)
            res.details = f"RECOVERED_FEN={rec.fen} CONF={rec.min_confidence:.2f}/{rec.avg_confidence:.2f}"
            return res

        # If opponent king is in check, we already delivered check and it's opponent's turn
        opp_color = "b" if self.color == "w" else "w"
        if rec.pieces and is_king_in_check(rec.pieces, opp_color) and not is_king_in_check(rec.pieces, self.color):
            opp_fen = board_pieces_to_fen(rec.pieces, side_to_move=opp_color)
            self.start_fen = opp_fen
            self.moves = []
            self.last_assumed_promo_idx = None
            return StepResult(
                status="WAIT",
                color=self.color,
                details=f"RECOVERED_OPP_TURN_FEN={opp_fen}",
            )

        return StepResult(
            status="AMBIGUOUS",
            color=self.color,
            details=f"RECOVERY_FAILED valid={rec.is_valid} conf={rec.min_confidence:.2f} {rec.details}".strip(),
        )

    def play_now(self, movetime_ms: int = 150) -> StepResult:
        """Compute and commit best move from current move list without image matching."""
        geom = self.geometry or BoardGeometry.default_for(REF_SCREEN_W, REF_SCREEN_H)
        analysis = self.engine.get_best_move(self.moves, movetime_ms, start_fen=self.start_fen)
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
    if tracker.start_fen is not None:
        payload["start_fen"] = tracker.start_fen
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

    p_rec = sub.add_parser("recognize", help="Recognize an arbitrary board position (FEN) from screenshot")
    p_rec.add_argument("image", type=Path)
    p_rec.add_argument("--color", choices=("w", "b"), default=None, help="Optional player side override")

    p_nfen = sub.add_parser("new_fen", help="Initialize state from an arbitrary FEN (e.g. daily puzzle)")
    p_nfen.add_argument("fen", type=str)
    p_nfen.add_argument("--color", choices=("w", "b"), default=None)
    p_nfen.add_argument("moves", nargs="*")

    p_sp = sub.add_parser("sync_puzzle", help="Calibrate, recognize puzzle FEN, and compute move 1")
    p_sp.add_argument("image", type=Path)
    p_sp.add_argument("movetime", type=int, nargs="?", default=500)
    p_sp.add_argument("--fen", type=str, default=None, help="Optional visually verified FEN override")
    p_sp.add_argument("--color", choices=("w", "b"), default=None, help="Optional player side override")

    p_lt = sub.add_parser("learn_templates", help="Learn exact 6-piece templates from a startpos screenshot")
    p_lt.add_argument("image", type=Path)
    p_lt.add_argument("--color", choices=("w", "b"), default=None)
    p_lt.add_argument("--out", type=Path, default=DEFAULT_TEMPLATES_FILE)

    args = parser.parse_args(argv)

    if args.cmd == "calibrate":
        im = Image.open(args.image)
        geom = calibrate_board(
            im, screen_w=args.screen_w, screen_h=args.screen_h, y0_override=args.board_y0
        )
        color, counts, _ = detect_my_color(im, geom)
        print(json.dumps({"geometry": geom.to_dict(), "color": color, "counts": counts}, indent=2))
        return 0

    if args.cmd == "learn_templates":
        im = Image.open(args.image)
        geom = calibrate_board(
            im, screen_w=args.screen_w, screen_h=args.screen_h, y0_override=args.board_y0
        )
        learn_piece_templates_from_startpos(im, geom, my_color=args.color, save_path=args.out)
        print(f"LEARNED_TEMPLATES {args.out}")
        return 0

    if args.cmd == "new":
        args.state.parent.mkdir(parents=True, exist_ok=True)
        state = {"color": args.color, "moves": list(args.moves)}
        args.state.write_text(json.dumps(state, indent=2), encoding="utf-8")
        print("NEW GAME", state)
        return 0

    if args.cmd == "new_fen":
        args.state.parent.mkdir(parents=True, exist_ok=True)
        parts = args.fen.strip().split()
        turn = parts[1] if len(parts) >= 2 and parts[1] in ("w", "b") else "w"
        color = args.color or turn
        state = {"color": color, "start_fen": args.fen.strip(), "moves": list(args.moves)}
        args.state.write_text(json.dumps(state, indent=2), encoding="utf-8")
        print("NEW PUZZLE", state)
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
        if args.cmd == "recognize":
            rec = recognize_board_fen(
                args.image,
                my_color=args.color,
                engine=engine,
                screen_w=args.screen_w,
                screen_h=args.screen_h,
                y0_override=args.board_y0,
            )
            print(
                json.dumps(
                    {
                        "fen": rec.fen,
                        "color": rec.color,
                        "is_valid": rec.is_valid,
                        "min_confidence": round(rec.min_confidence, 4),
                        "avg_confidence": round(rec.avg_confidence, 4),
                        "details": rec.details,
                        "geometry": rec.geometry.to_dict(),
                    },
                    indent=2,
                )
            )
            return 0 if rec.is_valid else 2

        if args.cmd == "sync_puzzle":
            tracker = GameTracker(engine, move_mode=args.move_mode)
            res = tracker.sync_puzzle(
                args.image,
                movetime_ms=args.movetime,
                fen_override=args.fen,
                color_override=args.color,
                screen_w=args.screen_w,
                screen_h=args.screen_h,
                y0_override=args.board_y0,
            )
            if res.status in ("OK", "WAIT", "GAME_OVER"):
                _save_state(args.state, tracker)
            print(_format_step_output(res))
            return 0 if res.status != "AMBIGUOUS" else 2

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
            start_fen=str(state["start_fen"]) if state.get("start_fen") else None,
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
