"""Unit tests for scripts/chess_engine.py (vision, calibration, Stockfish, ponder, CLI)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import chess_engine as ce  # noqa: E402


def render_synthetic_board(
    fen: str,
    *,
    my_color: str = "w",
    dark_mode: bool = True,
    width: int = 1170,
    height: int = 2532,
    board_y0: int = 832,
    highlight_squares: tuple[str, ...] = (),
) -> Image.Image:
    """Render a realistic Duolingo Chess portrait screenshot for testing."""
    bg = (19, 31, 36) if dark_mode else (255, 255, 255)
    im = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(im)

    if dark_mode:
        light_sq = (56, 70, 79)
        dark_sq = (32, 46, 54)
        yel_sq = (128, 122, 62)
        white_piece = (238, 242, 245)
        black_piece = (95, 108, 118)
    else:
        light_sq = (242, 245, 248)
        dark_sq = (146, 188, 128)
        yel_sq = (245, 232, 140)
        white_piece = (200, 208, 214)  # matches Duolingo light-mode white-piece shading/outline
        black_piece = (62, 70, 78)

    sq = width / 8.0
    occ = ce.fen_to_board(fen)

    for row in range(8):
        for col in range(8):
            x1 = int(round(col * sq))
            y1 = int(round(board_y0 + row * sq))
            x2 = int(round((col + 1) * sq))
            y2 = int(round(board_y0 + (row + 1) * sq))
            sq_name = ce.colrow_to_sq(col, row, my_color)
            if sq_name in highlight_squares:
                fill = yel_sq
            else:
                fill = light_sq if (row + col) % 2 == 0 else dark_sq
            draw.rectangle([x1, y1, x2, y2], fill=fill)

            piece = occ[sq_name]
            if piece != ".":
                cx = (x1 + x2) / 2.0
                cy = (y1 + y2) / 2.0
                r = sq * 0.24
                pcol = white_piece if piece == "w" else black_piece
                draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=pcol)

    return im


class TestBoardCalibrationAndVision(unittest.TestCase):
    START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"

    def test_calibrate_dark_and_light_modes_multiple_resolutions(self) -> None:
        cases = [
            (1170, 2532, 832, True),
            (1170, 2532, 832, False),
            (1080, 2400, 740, True),
            (585, 1266, 416, True),  # 0.5x downscaled screenshot
        ]
        for w, h, y0, dark in cases:
            with self.subTest(w=w, h=h, y0=y0, dark=dark):
                im = render_synthetic_board(
                    self.START_FEN,
                    dark_mode=dark,
                    width=w,
                    height=h,
                    board_y0=y0,
                    highlight_squares=("e2", "e4"),
                )
                geom = ce.calibrate_board(im, screen_w=1170, screen_h=2532)
                self.assertTrue(geom.calibrated)
                self.assertLessEqual(abs(geom.y0 - y0), 3.0)
                # Screen coordinate mapping should agree across native & 0.5x screenshot
                if w in (1170, 585) and y0 in (832, 416):
                    ex, ey = geom.sq_to_screen_xy("e2", "w")
                    self.assertLessEqual(abs(ex - 658), 3)
                    self.assertLessEqual(abs(ey - 1782), 5)

    def test_detect_color_and_classify_both_themes(self) -> None:
        for dark in (True, False):
            for my_color in ("w", "b"):
                im = render_synthetic_board(self.START_FEN, my_color=my_color, dark_mode=dark)
                geom = ce.calibrate_board(im)
                detected, _, _ = ce.detect_my_color(im, geom)
                self.assertEqual(detected, my_color)
                occ, _, _ = ce.classify_board_image(im, my_color, geom)
                expected = ce.fen_to_board(self.START_FEN)
                self.assertEqual(occ, expected)


class TestStockfishAndTracker(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.engine = ce.StockfishEngine(threads=1, hash_mb=32)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.engine.close()

    def test_full_opening_step_retry_and_ponder(self) -> None:
        self.engine.new_game()
        tracker = ce.GameTracker(self.engine, move_mode="hybrid")

        # Initial board as White -> sync_opening plays e2e4
        im0 = render_synthetic_board(
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", my_color="w"
        )
        r0 = tracker.sync_opening(im0, movetime_ms=60)
        self.assertEqual(r0.status, "OK")
        self.assertEqual(r0.color, "w")
        self.assertEqual(r0.best_move, "e2e4")
        self.assertEqual(r0.gesture, "drag")

        # Opponent has not moved yet -> WAIT
        fen_after_e4, _ = self.engine.get_fen_and_legal(["e2e4"])
        im1 = render_synthetic_board(fen_after_e4, my_color="w", highlight_squares=("e2", "e4"))
        r_wait = tracker.step(im1, movetime_ms=60)
        self.assertEqual(r_wait.status, "WAIT")

        # Suppose our e2e4 didn't register -> RETRY_LAST (forces double-tap!)
        r_retry = tracker.step(im0, movetime_ms=60)
        self.assertEqual(r_retry.status, "RETRY_LAST")
        self.assertEqual(r_retry.best_move, "e2e4")
        self.assertEqual(r_retry.gesture, "tap")

        # Precompute ponder response to e7e5
        self.engine.start_ponder(["e2e4"], "e7e5", movetime_ms=80)
        time.sleep(0.25)

        fen_after_e5, _ = self.engine.get_fen_and_legal(["e2e4", "e7e5"])
        im2 = render_synthetic_board(fen_after_e5, my_color="w", highlight_squares=("e7", "e5"))
        r2 = tracker.step(im2, movetime_ms=60)
        self.assertEqual(r2.status, "OK")
        self.assertEqual(r2.opp_move, "e7e5")
        self.assertTrue(r2.from_ponder_cache)
        self.assertIsNotNone(r2.best_move)

    def test_black_blind_opening_sync_and_promotion_coords(self) -> None:
        self.engine.new_game()
        tracker = ce.GameTracker(self.engine)
        # Simulate White played 1. e4 and Black's blind 1... e6 registered
        fen_e4_e6, _ = self.engine.get_fen_and_legal(["e2e4", "e7e6"])
        im = render_synthetic_board(fen_e4_e6, my_color="b", highlight_squares=("e7", "e6"))
        res = tracker.sync_opening(im, movetime_ms=60)
        self.assertEqual(res.status, "WAIT")
        self.assertEqual(res.color, "b")
        self.assertEqual(tracker.moves, ["e2e4", "e7e6"])

        geom = ce.BoardGeometry.default_for(1170, 2532)
        qx, qy = geom.promotion_choice_screen_xy("e8", "q", "w")
        rx, ry = geom.promotion_choice_screen_xy("e8", "r", "w")
        nx, ny = geom.promotion_choice_screen_xy("e8", "n", "w")
        self.assertEqual(qx, rx)
        self.assertEqual(qx, nx)
        self.assertLess(qy, ry)
        self.assertLess(ry, ny)

    def test_gesture_mode_policy(self) -> None:
        self.assertEqual(ce.choose_gesture_mode("e2e4", "hybrid"), "drag")
        self.assertEqual(ce.choose_gesture_mode("e4e5", "hybrid"), "drag")
        self.assertEqual(ce.choose_gesture_mode("d1h5", "hybrid"), "tap")
        self.assertEqual(ce.choose_gesture_mode("g1f3", "hybrid"), "tap")
        self.assertEqual(ce.choose_gesture_mode("e1g1", "hybrid"), "tap")
        self.assertEqual(ce.choose_gesture_mode("e7e8q", "hybrid"), "tap")
        self.assertEqual(ce.choose_gesture_mode("e2e4", "hybrid", is_retry=True), "tap")
        self.assertEqual(ce.choose_gesture_mode("e2e4", "tap"), "tap")

    def test_cli_sync1_and_step(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            state_file = tmp / "state.json"
            img0 = tmp / "b0.png"
            img1 = tmp / "b1.png"

            im0 = render_synthetic_board(
                "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", my_color="w"
            )
            im0.save(img0)
            p0 = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "chess_engine.py"), "--state", str(state_file), "sync1", str(img0), "60"],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("STATUS=OK", p0.stdout)
            self.assertIn("BEST=e2e4", p0.stdout)

            fen_e5, _ = self.engine.get_fen_and_legal(["e2e4", "e7e5"])
            render_synthetic_board(fen_e5, my_color="w", highlight_squares=("e7", "e5")).save(img1)
            p1 = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "chess_engine.py"), "--state", str(state_file), "step", str(img1), "60"],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("STATUS=OK", p1.stdout)
            self.assertIn("OPP=e7e5", p1.stdout)
            saved = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["moves"][:2], ["e2e4", "e7e5"])


if __name__ == "__main__":
    unittest.main()
