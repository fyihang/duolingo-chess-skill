"""Unit tests for scripts/auto_play.py UI state machine and game controller."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import auto_play as ap  # noqa: E402
from pinky_mcp import parse_screen  # noqa: E402


class TestUIStateMachine(unittest.TestCase):
    def test_lobby_detection(self) -> None:
        screen = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[1] text "开启对局" @228,211\n'
            '[11] button "挑战奥斯卡" @585,1154\n'
            '[13] button "挑战随机对手" @585,1664 selected\n'
            '[14] button "开始对局、+\u200e30\u200e 经验" @585,1900\n'
        )
        self.assertEqual(ap.detect_ui_state(screen), "LOBBY")

    def test_active_board_vs_game_over_overlay(self) -> None:
        active = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[26] button "退出" @108,252\n'
            '[28] button @120,2306\n'
            'ocr "9:43" @413,251\n'
        )
        self.assertEqual(ap.detect_ui_state(active), "MATCH_ACTIVE")

        over = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[26] button "退出" @108,252\n'
            '[105] button "再来一次" @1086,1973\n'
            '[106] button "晒一晒" @585,2142\n'
            '[30] button "继续" @585,2310\n'
        )
        self.assertEqual(ap.detect_ui_state(over), "GAME_OVER_OVERLAY")
        btn = ap.select_post_game_button(over)
        self.assertIsNotNone(btn)
        self.assertEqual(btn.clean_label, "继续")

    def test_cooldown_detection_and_parsing(self) -> None:
        cd = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[36] text "你弃局太多了，请稍等" @585,1673\n'
            '[233] text "还剩 \u200e58:06\u200e" @636,1868\n'
            '[25] button "取消" @585,2310\n'
        )
        self.assertEqual(ap.detect_ui_state(cd), "COOLDOWN")
        self.assertEqual(ap.extract_cooldown_seconds(cd), 58 * 60 + 6)

    def test_post_game_avoids_share_and_review(self) -> None:
        lb = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[189] text "你现在位居榜首！这波爬榜太猛了" @585,631\n'
            '[209] button "去分享" @125,2286\n'
            '[210] button "耶！\u200e钗头凤\u200e真棒！" @674,2286\n'
        )
        self.assertEqual(ap.detect_ui_state(lb), "POST_GAME_DIALOG")
        btn = ap.select_post_game_button(lb)
        self.assertIsNotNone(btn)
        self.assertEqual(btn.ref, 210)

        milestone = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[187] text "再赢多几局，拿下象阶！" @585,1643\n'
            '[188] button "我可以！" @585,2310\n'
        )
        self.assertEqual(ap.detect_ui_state(milestone), "POST_GAME_DIALOG")
        self.assertEqual(ap.select_post_game_button(milestone).ref, 188)

    def test_outcome_inference(self) -> None:
        timeout = parse_screen('[31] text "你超时了！" @228,2147\n[30] button "继续" @669,2310\n')
        self.assertEqual(ap.infer_game_outcome(timeout, "cp 50"), "loss")

        mate_win = parse_screen('[30] button "继续" @585,2310\n')
        self.assertEqual(ap.infer_game_outcome(mate_win, "mate 1"), "win")

    def test_arg_parser_defaults(self) -> None:
        args = ap.build_arg_parser().parse_args(["--games", "3", "--mode", "oscar", "--human-delay", "0.2,0.8"])
        self.assertEqual(args.games, 3)
        self.assertEqual(args.mode, "oscar")
        self.assertEqual(args.human_delay, (0.2, 0.8))
        self.assertTrue(args.ponder)


if __name__ == "__main__":
    unittest.main()
