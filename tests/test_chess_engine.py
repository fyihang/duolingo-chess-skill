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
    use_piece_shapes: bool = False,
    low_contrast_light: bool = False,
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
        if low_contrast_light:
            light_sq = (255, 255, 255)
            dark_sq = (243, 244, 246)
        else:
            light_sq = (242, 245, 248)
            dark_sq = (146, 188, 128)
        yel_sq = (245, 232, 140)
        white_piece = (200, 208, 214)  # matches Duolingo light-mode white-piece shading/outline
        black_piece = (62, 70, 78)

    sq = width / 8.0
    occ = ce.fen_to_board(fen)
    # Also parse exact piece letters for shape rendering
    exact_pieces: dict[str, str] = {}
    for r_idx, row_str in enumerate(fen.split()[0].split("/")):
        rank = 8 - r_idx
        f_idx = 0
        for ch in row_str:
            if ch.isdigit():
                for _ in range(int(ch)):
                    exact_pieces[chr(ord("a") + f_idx) + str(rank)] = "."
                    f_idx += 1
            else:
                exact_pieces[chr(ord("a") + f_idx) + str(rank)] = ch
                f_idx += 1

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
                pcol = white_piece if piece == "w" else black_piece
                if use_piece_shapes:
                    pt = exact_pieces[sq_name].lower()
                    tmpl_rows = ce.DEFAULT_PIECE_TEMPLATE_STRINGS[pt]
                    # Paint the 16x16 template inside [-0.46..+0.46] of square
                    cell_w = (0.92 * sq) / 16.0
                    ox = cx - 0.46 * sq
                    oy = cy - 0.46 * sq
                    for gy, r_str in enumerate(tmpl_rows):
                        for gx, ch in enumerate(r_str):
                            if ch == "#":
                                rx0 = int(round(ox + gx * cell_w))
                                ry0 = int(round(oy + gy * cell_w))
                                rx1 = int(round(ox + (gx + 1) * cell_w))
                                ry1 = int(round(oy + (gy + 1) * cell_w))
                                draw.rectangle([rx0, ry0, rx1, ry1], fill=pcol)
                else:
                    r = sq * 0.24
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

    def test_calibrate_low_contrast_daily_puzzle_board(self) -> None:
        # Matches Duolingo iOS daily puzzle light mode: white bg, (255,255,255) vs (243,244,246), y0=930
        puzzle_fen = "r5k1/1p2rppp/p4q2/P1pQ4/8/6P1/1b3P1P/3RR1K1 w - - 0 1"
        im = render_synthetic_board(
            puzzle_fen,
            my_color="w",
            dark_mode=False,
            board_y0=930,
            use_piece_shapes=True,
            low_contrast_light=True,
        )
        geom = ce.calibrate_board(im, screen_w=1170, screen_h=2532)
        self.assertTrue(geom.calibrated)
        self.assertLessEqual(abs(geom.y0 - 930), 6.0)

    def test_recognize_board_fen_white_and_black_and_template_learning(self) -> None:
        # Learn templates from synthetic startpos and verify recognition on arbitrary FENs
        start_im = render_synthetic_board(
            self.START_FEN, my_color="w", dark_mode=False, use_piece_shapes=True, low_contrast_light=True
        )
        with tempfile.TemporaryDirectory() as td:
            tpath = Path(td) / "templates.json"
            learned = ce.learn_piece_templates_from_startpos(start_im, save_path=tpath)
            self.assertEqual(set(learned.keys()), {"p", "n", "b", "r", "q", "k"})
            reloaded = ce.load_piece_templates(tpath)
            self.assertEqual(len(reloaded["n"]), 256)

        # White-to-move 3-move back-rank puzzle
        fen_w = "r5k1/1p2rppp/p4q2/P1pQ4/8/6P1/1b3P1P/3RR1K1 w - - 0 1"
        im_w = render_synthetic_board(
            fen_w, my_color="w", dark_mode=False, board_y0=930, use_piece_shapes=True, low_contrast_light=True
        )
        rec_w = ce.recognize_board_fen(im_w, templates=learned)
        self.assertTrue(rec_w.is_valid)
        self.assertEqual(rec_w.color, "w")
        self.assertEqual(rec_w.fen, fen_w)

        # Black-to-move flipped puzzle (valid legal position: White king not in check!)
        fen_b = "3r2k1/5ppp/8/8/8/8/5PPP/6K1 b - - 0 1"
        im_b = render_synthetic_board(
            fen_b, my_color="b", dark_mode=True, board_y0=930, use_piece_shapes=True
        )
        rec_b = ce.recognize_board_fen(im_b, templates=learned)
        self.assertTrue(rec_b.is_valid)
        self.assertEqual(rec_b.color, "b")
        self.assertEqual(rec_b.fen.split()[0], fen_b.split()[0])
        self.assertEqual(rec_b.fen.split()[1], "b")

        # Clustered top-edge White promotion endgame must NOT flip to Black!
        fen_top_promo = "8/4k1PK/5q1P/8/8/8/8/8 w - - 0 1"
        im_tp = render_synthetic_board(
            fen_top_promo, my_color="w", dark_mode=False, board_y0=816, use_piece_shapes=True, low_contrast_light=True
        )
        rec_tp = ce.recognize_board_fen(im_tp, templates=learned)
        self.assertTrue(rec_tp.is_valid)
        self.assertEqual(rec_tp.color, "w")
        self.assertEqual(rec_tp.fen, fen_top_promo)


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

        # Simulate arbitrary manual Black move 1 (e.g. 1. d4 Nf6) and 3-ply (1. e4 c5 2. Nf3)
        tracker_manual = ce.GameTracker(self.engine)
        fen_d4_nf6, _ = self.engine.get_fen_and_legal(["d2d4", "g8f6"])
        im_manual = render_synthetic_board(fen_d4_nf6, my_color="b", highlight_squares=("g8", "f6"))
        res_m = tracker_manual.sync_opening(im_manual, movetime_ms=60)
        self.assertEqual(res_m.status, "WAIT")
        self.assertEqual(tracker_manual.moves, ["d2d4", "g8f6"])

        tracker_3ply = ce.GameTracker(self.engine)
        fen_3ply, _ = self.engine.get_fen_and_legal(["e2e4", "c7c5", "g1f3"])
        im_3ply = render_synthetic_board(fen_3ply, my_color="b", highlight_squares=("g1", "f3"))
        res_3 = tracker_3ply.sync_opening(im_3ply, movetime_ms=60)
        self.assertEqual(res_3.status, "OK")
        self.assertEqual(tracker_3ply.moves[:3], ["e2e4", "c7c5", "g1f3"])

        geom = ce.BoardGeometry.default_for(1170, 2532, y0_override=816)
        qx, qy = geom.promotion_choice_screen_xy("e8", "q", "w")
        rx, ry = geom.promotion_choice_screen_xy("e8", "r", "w")
        bx, by = geom.promotion_choice_screen_xy("e8", "b", "w")
        nx, ny = geom.promotion_choice_screen_xy("e8", "n", "w")
        # Horizontal popover: Q, R, B, N sit left-to-right on the same row below the top rank
        self.assertEqual(qy, ry)
        self.assertEqual(ry, by)
        self.assertEqual(by, ny)
        self.assertLess(qx, rx)
        self.assertLess(rx, bx)
        self.assertLess(bx, nx)

        # Verify edge-clamped right-edge promotion (h8) matches measured Duolingo iOS centers (<3px)
        hq, hqy = geom.promotion_choice_screen_xy("h8", "q", "w")
        hr, _ = geom.promotion_choice_screen_xy("h8", "r", "w")
        hb, _ = geom.promotion_choice_screen_xy("h8", "b", "w")
        hn, _ = geom.promotion_choice_screen_xy("h8", "n", "w")
        self.assertLessEqual(abs(hq - 642), 3)
        self.assertLessEqual(abs(hr - 781), 3)
        self.assertLessEqual(abs(hb - 915), 3)
        self.assertLessEqual(abs(hn - 1056), 3)
        self.assertLessEqual(abs(hqy - 1183), 3)

    def test_gesture_mode_policy(self) -> None:
        self.assertEqual(ce.choose_gesture_mode("e2e4", "hybrid"), "drag")
        self.assertEqual(ce.choose_gesture_mode("e4e5", "hybrid"), "drag")
        self.assertEqual(ce.choose_gesture_mode("e1e2", "hybrid", from_piece_is_king=True), "drag")
        self.assertEqual(ce.choose_gesture_mode("g1f3", "hybrid"), "drag")
        self.assertEqual(ce.choose_gesture_mode("b8c6", "hybrid"), "drag")
        self.assertEqual(ce.choose_gesture_mode("d1h5", "hybrid"), "tap")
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

    def test_puzzle_solver_variable_move_counts_and_non_mate(self) -> None:
        # Use built-in synthetic templates so unit tests stay isolated from ~/.cache learned templates
        synth_templates = ce.default_piece_templates()
        # 1) Mate in 1 (1 move, White)
        fen_m1 = "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"
        im_m1 = render_synthetic_board(
            fen_m1, my_color="w", dark_mode=False, board_y0=930, use_piece_shapes=True, low_contrast_light=True
        )
        t1 = ce.GameTracker(self.engine, move_mode="hybrid")
        r1 = t1.sync_puzzle(im_m1, movetime_ms=150, templates=synth_templates)
        self.assertEqual(r1.status, "OK")
        self.assertEqual(r1.best_move, "d1d8")
        self.assertIn("mate 1", r1.score)

        # 2) Non-mate 2-move tactical fork (Black to move: 1... Ne2+ forks Kg1 & Qc1 -> 2... Nxc1)
        fen_fork = "6k1/5ppp/8/8/3n4/8/5PPP/2Q3K1 b - - 0 1"
        im_fork = render_synthetic_board(
            fen_fork, my_color="b", dark_mode=True, board_y0=930, use_piece_shapes=True
        )
        t_fork = ce.GameTracker(self.engine, move_mode="hybrid")
        rf = t_fork.sync_puzzle(im_fork, movetime_ms=200, templates=synth_templates)
        self.assertEqual(rf.status, "OK")
        self.assertEqual(rf.color, "b")
        self.assertEqual(rf.best_move, "d4e2")
        fen_after_kf1, _ = self.engine.get_fen_and_legal(["d4e2", "g1f1"], start_fen=fen_fork)
        im_fork2 = render_synthetic_board(
            fen_after_kf1, my_color="b", dark_mode=True, board_y0=930, use_piece_shapes=True
        )
        rf2 = t_fork.step(im_fork2, movetime_ms=200)
        self.assertEqual(rf2.status, "OK")
        self.assertEqual(rf2.opp_move, "g1f1")
        self.assertEqual(rf2.best_move, "e2c1")

        # 3) Mate in 3 (3 moves, full multi-step sequence via sync_puzzle + step)
        fen_m3 = "r5k1/1p2rppp/p4q2/P1pQ4/8/6P1/1b3P1P/3RR1K1 w - - 0 1"
        im0 = render_synthetic_board(
            fen_m3, my_color="w", dark_mode=False, board_y0=930, use_piece_shapes=True, low_contrast_light=True
        )
        t3 = ce.GameTracker(self.engine, move_mode="hybrid")
        s1 = t3.sync_puzzle(im0, movetime_ms=200, templates=synth_templates)
        self.assertEqual(s1.status, "OK")
        self.assertEqual(s1.best_move, "d5d8")

        fen_after_rxd8, _ = self.engine.get_fen_and_legal(["d5d8", "a8d8"], start_fen=fen_m3)
        im1 = render_synthetic_board(
            fen_after_rxd8, my_color="w", dark_mode=False, board_y0=930, use_piece_shapes=True, low_contrast_light=True
        )
        s2 = t3.step(im1, movetime_ms=200)
        self.assertEqual(s2.status, "OK")
        self.assertEqual(s2.opp_move, "a8d8")
        self.assertEqual(s2.best_move, "d1d8")

        fen_after_re8, _ = self.engine.get_fen_and_legal(
            ["d5d8", "a8d8", "d1d8", "e7e8"], start_fen=fen_m3
        )
        im2 = render_synthetic_board(
            fen_after_re8, my_color="w", dark_mode=False, board_y0=930, use_piece_shapes=True, low_contrast_light=True
        )
        s3 = t3.step(im2, movetime_ms=200)
        self.assertEqual(s3.status, "OK")
        self.assertEqual(s3.opp_move, "e7e8")
        self.assertIn(s3.best_move, ("e1e8", "d8e8"))

    def test_cli_recognize_and_sync_puzzle(self) -> None:
        fen_m3 = "r5k1/1p2rppp/p4q2/P1pQ4/8/6P1/1b3P1P/3RR1K1 w - - 0 1"
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            state_file = tmp / "puzzle_state.json"
            img0 = tmp / "p0.png"
            render_synthetic_board(
                fen_m3, my_color="w", dark_mode=False, board_y0=930, use_piece_shapes=True, low_contrast_light=True
            ).save(img0)

            pr = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "chess_engine.py"), "recognize", str(img0)],
                capture_output=True,
                text=True,
                check=True,
            )
            rec_data = json.loads(pr.stdout)
            self.assertTrue(rec_data["is_valid"])
            self.assertEqual(rec_data["fen"], fen_m3)

            ps = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "chess_engine.py"),
                    "--state",
                    str(state_file),
                    "sync_puzzle",
                    str(img0),
                    "150",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("STATUS=OK", ps.stdout)
            self.assertIn("BEST=d5d8", ps.stdout)
            saved = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["start_fen"], fen_m3)
            self.assertEqual(saved["moves"], ["d5d8"])


if __name__ == "__main__":
    unittest.main()
