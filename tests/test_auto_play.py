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
            '[16] text "对战记录" @585,2116\n'
            '[18] button "复盘对局" @986,2293\n'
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

        # wait_for timeout echoing searched keywords must NOT trigger COOLDOWN
        wf_timeout = parse_screen(
            'timeout · waited 35000ms for any of ["退出", "你弃局太多了", "Please wait"]\n'
        )
        self.assertEqual(ap.detect_ui_state(wf_timeout), "UNKNOWN")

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

        # Rank-up celebration modal where buttons are only exposed via OCR
        rank_up = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[116] text "看你多厉害！你的赢局数正在飞速上升。" @585,1844\n'
            'ocr "象阶" @583,674\n'
            'ocr "晒一下" @582,2149\n'
            'ocr "继续" @584,2313\n'
        )
        self.assertEqual(ap.detect_ui_state(rank_up), "POST_GAME_DIALOG")
        ru_btn = ap.select_post_game_button(rank_up)
        self.assertIsNotNone(ru_btn)
        self.assertEqual(ru_btn.ref, -1)
        self.assertEqual((ru_btn.x, ru_btn.y), (584, 2313))

        # Daily quest completion chest popup
        chest = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[118] text "所有每日特别任务都完成啦！" @585,486\n'
            '[129] button "打开宝箱" @585,2310\n'
        )
        self.assertEqual(ap.detect_ui_state(chest), "POST_GAME_DIALOG")
        self.assertEqual(ap.select_post_game_button(chest).ref, 129)

    def test_outcome_inference(self) -> None:
        timeout = parse_screen('[31] text "你超时了！" @228,2147\n[30] button "继续" @669,2310\n')
        self.assertEqual(ap.infer_game_outcome(timeout, "cp 50"), "loss")

        opp_resigned = parse_screen('[34] text "你的对手认输了！" @386,2147\n[33] button "继续" @669,2310\n')
        self.assertEqual(ap.infer_game_outcome(opp_resigned, "cp 1060"), "win")

        checkmated_loss = parse_screen('[34] text "你被将杀了！" @386,2147\n[33] button "继续" @669,2310\n')
        self.assertEqual(ap.infer_game_outcome(checkmated_loss, "mate -1"), "loss")

        draw_zh = parse_screen('[34] text "这局和了" @386,2147\n[33] button "继续" @669,2310\n')
        self.assertEqual(ap.detect_ui_state(draw_zh), "GAME_OVER_OVERLAY")
        self.assertEqual(ap.infer_game_outcome(draw_zh, "cp 0"), "draw")

        mate_win = parse_screen('[30] button "继续" @585,2310\n')
        self.assertEqual(ap.infer_game_outcome(mate_win, "mate 1"), "win")
        self.assertEqual(ap.infer_game_outcome(mate_win, "mate -1"), "loss")

    def test_arg_parser_defaults(self) -> None:
        args = ap.build_arg_parser().parse_args(["--games", "3", "--mode", "oscar", "--human-delay", "0.2,0.8"])
        self.assertEqual(args.games, 3)
        self.assertEqual(args.mode, "oscar")
        self.assertEqual(args.human_delay, (0.2, 0.8))
        self.assertTrue(args.ponder)

    def test_daily_puzzle_ui_states_and_buttons(self) -> None:
        puzzle_home = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[35] text "多儿每日谜题" @585,225\n'
            '[37] button "破解谜题" @585,1377\n'
        )
        self.assertEqual(ap.detect_ui_state(puzzle_home), "PUZZLE_HOME")

        puzzle_home_done = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[35] text "多儿每日谜题" @585,225\n'
            '[53] button "重来" @319,1377\n'
            '[54] button "去分享" @850,1377\n'
        )
        self.assertEqual(ap.detect_ui_state(puzzle_home_done), "PUZZLE_HOME")

        puzzle_active = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[27] button "退出" @108,252\n'
            '[45] text "\u200e3\u200e 步内破解" @585,474\n'
            '[46] text "谜题时间！让我看看你的实力，高手！" @738,745\n'
        )
        self.assertEqual(ap.detect_ui_state(puzzle_active), "PUZZLE_ACTIVE")
        self.assertIsNone(ap.infer_puzzle_color_hint(puzzle_active))

        puzzle_solved = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[27] button "退出" @108,252\n'
            '[47] text "太棒了！下次见！" @678,745\n'
            '[48] text "完美破解！" @278,2123\n'
            '[49] button "轻松碾压！" @585,2286\n'
        )
        self.assertEqual(ap.detect_ui_state(puzzle_solved), "PUZZLE_SOLVED")
        btn = ap.select_post_game_button(puzzle_solved)
        self.assertIsNotNone(btn)
        self.assertEqual(btn.ref, 49)

        puzzle_summary = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[50] button "分享战绩" @585,2142\n'
            '[51] button "继续" @585,2310\n'
            'ocr "完美解决！" @536,1376\n'
        )
        self.assertEqual(ap.detect_ui_state(puzzle_summary), "PUZZLE_SOLVED")
        btn2 = ap.select_post_game_button(puzzle_summary)
        self.assertIsNotNone(btn2)
        self.assertEqual(btn2.ref, 51)

        puzzle_retry = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[27] button "退出" @108,252\n'
            '[46] text "再试一次！" @738,745\n'
        )
        self.assertEqual(ap.detect_ui_state(puzzle_retry), "PUZZLE_RETRY")

        self.assertEqual(
            ap.infer_puzzle_color_hint(parse_screen('[1] text "黑方行棋" @500,500\n')), "b"
        )
        self.assertEqual(
            ap.infer_puzzle_color_hint(parse_screen('[1] text "White to move" @500,500\n')), "w"
        )

    def test_arg_parser_puzzle_mode(self) -> None:
        args = ap.build_arg_parser().parse_args(
            ["--mode", "puzzle", "--fen", "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "--color", "w", "--replay-puzzle"]
        )
        self.assertEqual(args.mode, "puzzle")
        self.assertEqual(args.color, "w")
        self.assertTrue(args.replay_puzzle)
        self.assertIn("3R2K1", args.fen)

    def test_promotion_header_ignores_lesson_prompt_and_matches_in_board_popover(self) -> None:
        # Lesson prompt above board says "先捉双，再升变。" — must NOT trigger promotion popover!
        prompt_only = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[25] button "退出" @108,252\n'
            '[224] text "先捉双，再升变。" @678,637\n'
            'ocr "先捉双，再升变。" @678,637\n'
        )
        self.assertIsNone(ap.find_promotion_header(prompt_only, board_y0=816, board_size=1170))

        # Real promotion popover inside board has OCR title "兵升变" at y=1050
        with_popover = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[25] button "退出" @108,252\n'
            '[224] text "先捉双，再升变。" @678,637\n'
            'ocr "兵升变" @836,1050\n'
        )
        hdr = ap.find_promotion_header(with_popover, board_y0=816, board_size=1170)
        self.assertIsNotNone(hdr)
        self.assertEqual((hdr.x, hdr.y), (836, 1050))

    def test_post_game_ocr_does_not_tap_static_praise_heading(self) -> None:
        # "真棒！" as plain OCR toast is NOT a clickable button; only "继续" should be tapped
        screen = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            'ocr "真棒！" @238,2120\n'
        )
        self.assertIsNone(ap.select_post_game_button(screen))

    def test_multilingual_en_and_fr_ui_states_and_outcomes(self) -> None:
        # French lobby with official APK strings (Jouer contre quelqu'un / C'EST PARTI / Historique)
        fr_lobby = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[12] button "Jouer contre Oscar" @585,1154\n'
            '[14] button "Jouer contre quelqu\'un" @585,1664 selected\n'
            '[15] button "COMMENCER LA PARTIE +30 XP" @585,1900\n'
            '[18] button "Revoir" @986,2293\n'
        )
        self.assertEqual(ap.detect_ui_state(fr_lobby), "LOBBY")

        # French cooldown & time parsing
        fr_cd = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[36] text "Tu as abandonné trop de parties, merci de patienter" @585,1673\n'
            '[233] text "14:22 restantes" @636,1868\n'
            '[25] button "Annuler" @585,2310\n'
        )
        self.assertEqual(ap.detect_ui_state(fr_cd), "COOLDOWN")
        self.assertEqual(ap.extract_cooldown_seconds(fr_cd), 14 * 60 + 22)

        # EN & FR promotion headers inside board (longer than 12 chars!)
        fr_promo = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            'ocr "Promotion du pion" @645,1086\n'
        )
        self.assertIsNotNone(ap.find_promotion_header(fr_promo, board_y0=826, board_size=1170))
        en_promo = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            'ocr "Pawn promotion" @645,1086\n'
        )
        self.assertIsNotNone(ap.find_promotion_header(en_promo, board_y0=826, board_size=1170))

        # EN & FR win / loss / draw outcomes (must disambiguate checkmate vs checkmated & opponent timeout vs self timeout)
        fr_win = parse_screen('[34] text "Ton adversaire a abandonné !" @386,2147\n[33] button "Continuer" @669,2310\n')
        self.assertEqual(ap.infer_game_outcome(fr_win, "cp 0"), "win")
        fr_opp_to = parse_screen('[34] text "Le temps est écoulé pour ton adversaire !" @386,2147\n[33] button "Continuer" @669,2310\n')
        self.assertEqual(ap.infer_game_outcome(fr_opp_to, "cp 0"), "win")
        fr_loss = parse_screen('[34] text "Ton adversaire a fait échec et mat !" @386,2147\n[33] button "Continuer" @669,2310\n')
        self.assertEqual(ap.infer_game_outcome(fr_loss, "cp 0"), "loss")
        fr_draw = parse_screen('[34] text "C\'est une nulle." @386,2147\n[33] button "Continuer" @669,2310\n')
        self.assertEqual(ap.detect_ui_state(fr_draw), "GAME_OVER_OVERLAY")
        self.assertEqual(ap.infer_game_outcome(fr_draw, "cp 0"), "draw")
        en_loss = parse_screen('[34] text "Oscar checkmated you!" @386,2147\n[33] button "Continue" @669,2310\n')
        self.assertEqual(ap.infer_game_outcome(en_loss, "cp 0"), "loss")
        en_draw = parse_screen('[34] text "That\'s a draw." @386,2147\n[33] button "Continue" @669,2310\n')
        self.assertEqual(ap.infer_game_outcome(en_draw, "cp 0"), "draw")

        # Super upsell trap must NEVER click "CLAIM FREE SUPER" / "领取免费 Super" over "NO THANKS" / "不，谢谢"
        upsell_en = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[10] button "CLAIM FREE SUPER" @585,2142\n'
            '[11] button "NO THANKS" @585,2310\n'
        )
        btn_en = ap.select_post_game_button(upsell_en)
        self.assertIsNotNone(btn_en)
        self.assertEqual(btn_en.ref, 11)

        # Friend streak nudge popup must pick "不要提醒..." and never "提醒一下"
        nudge_zh = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[59] button "提醒一下" @585,2142\n'
            '[60] button "不要提醒\u200eMr Magic\u200e" @585,2310\n'
        )
        btn_nudge = ap.select_post_game_button(nudge_zh)
        self.assertIsNotNone(btn_nudge)
        self.assertEqual(btn_nudge.ref, 60)

        # 434-day streak celebration ("棒棒哒") must be clicked while avoiding "分享"
        streak_zh = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[52] button "分享" @125,2310\n'
            '[53] button "\u200e钗头凤\u200e棒棒哒！" @674,2310\n'
        )
        btn_streak = ap.select_post_game_button(streak_zh)
        self.assertIsNotNone(btn_streak)
        self.assertEqual(btn_streak.ref, 53)

    def test_ad_screen_safety_and_super_house_ad_avoidance(self) -> None:
        # 1) Third-party video ad during countdown: must detect AD_SCREEN and NOT click anything
        ad_countdown = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[1] button "5s后可跳过" @1020,140\n'
            '[2] button "立即下载" @585,2200\n'
            'ocr "继续观看" @585,1500\n'
            'ocr "立即领取" @585,1800\n'
        )
        self.assertEqual(ap.detect_ui_state(ad_countdown), "AD_SCREEN")
        self.assertIsNone(ap.select_ad_dismiss_button(ad_countdown))

        # 2) Third-party video ad after countdown finishes: ONLY click top-corner "跳过", ignore mid/bottom CTAs
        ad_skippable = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[1] button "跳过" @1040,140\n'
            '[2] button "立即下载" @585,2200\n'
            'ocr "立即领取" @585,1800\n'
        )
        self.assertEqual(ap.detect_ui_state(ad_skippable), "AD_SCREEN")
        skip_btn = ap.select_ad_dismiss_button(ad_skippable)
        self.assertIsNotNone(skip_btn)
        self.assertEqual(skip_btn.ref, 1)

        # 3) Duolingo Super house ad: must NEVER click "用 Super 跳过广告！", must click "不，谢谢"
        super_house_ad = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[10] button "用 Super 跳过广告！" @585,2142\n'
            '[11] button "不，谢谢" @585,2310\n'
        )
        self.assertEqual(ap.detect_ui_state(super_house_ad), "POST_GAME_DIALOG")
        decline = ap.select_post_game_button(super_house_ad)
        self.assertIsNotNone(decline)
        self.assertEqual(decline.ref, 11)


if __name__ == "__main__":
    unittest.main()
