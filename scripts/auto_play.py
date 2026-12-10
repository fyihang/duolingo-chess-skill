#!/usr/bin/env python3
"""Standalone autonomous Duolingo Chess player & Daily Puzzle solver via Pinky MCP + Stockfish.

Runs directly from the terminal with zero LLM tokens:
  python3 scripts/auto_play.py --games 3 --mode random
  python3 scripts/auto_play.py --wins 2 --mode random --movetime 150
  python3 scripts/auto_play.py --mode oscar --games 1
  python3 scripts/auto_play.py --mode current --dry-run
  python3 scripts/auto_play.py --mode puzzle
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

# Multilingual (ZH + EN + FR) UI keyword patterns verified against Duolingo iOS & Android 6.106.7 resources.arsc
EXIT_MATCH_LABELS = ("退出", "Quit", "Exit", "Resign", "Quitter", "Abandonner")
CONTINUE_BUTTON_LABELS = ("继续", "Continue", "Continuer", "Keep going")
GAME_OVER_END_BUTTON_LABELS = (
    "继续",
    "Continue",
    "Continuer",
    "再来一次",
    "Rematch",
    "Try again",
    "Réessaie",
    "晒一晒",
    "Show it off",
    "Partager la nouvelle",
    "复盘对局",
    "Review",
    "Revoir",
)
GAME_OVER_SIGNALS = (
    # ZH
    "再来一次",
    "晒一晒",
    "你超时了",
    "你已超时",
    "超时了",
    "时间用尽",
    "复盘对局",
    "太太太丝滑",
    "简直了！丝滑",
    "这局和了",
    "和了？",
    "平局",
    "逼和",
    "将杀",
    "认输",
    "弃局了",
    "胜利",
    "你赢了",
    "你输了",
    "下回再战",
    "此对局已取消",
    # EN
    "Rematch",
    "Show it off",
    "Checkmate",
    "Stalemate",
    "Timeout",
    "You took too long",
    "ran out of time",
    "Outta time",
    "Clocked",
    "You won",
    "You lost",
    "That's a draw",
    "That’s a draw",
    "It's a draw",
    "It’s a draw",
    "Drawn?",
    "Draw",
    "Match resigned",
    "opponent resigned",
    "opponent quit",
    "Smooooth",
    "Come back for another match",
    "match has been canceled",
    # FR
    "Échec et mat",
    "Pat !",
    "C'est un pat",
    "C’est un pat",
    "C'est une nulle",
    "C’est une nulle",
    "Match nul",
    "Temps écoulé",
    "trop de temps à jouer",
    "En PLS",
    "Partie abandonnée",
    "adversaire a abandonné",
    "adversaire a quitté",
    "Tu as gagné",
    "Tu as remporté",
    "Tu as perdu",
    "Joliii",
    "Partager la nouvelle",
    "Reviens vite pour une autre partie",
    "partie a été annulée",
)
COOLDOWN_SIGNALS = (
    "你弃局太多了",
    "弃局太多",
    "暂时无法开始对局",
    "You abandoned too many matches",
    "abandoned too many",
    "too many games",
    "Please wait",
    "Chess Matches are currently unavailable",
    "Tu as abandonné trop de parties",
    "merci de patienter",
    "ne sont pas disponibles pour le moment",
)
MATCHMAKING_SIGNALS = (
    "正在为你匹配",
    "匹配",
    "I’m finding you the perfect opponent",
    "I'm finding you the perfect opponent",
    "Finding",
    "Searching for",
    "Je cherche l'adversaire idéal",
    "Je cherche l’adversaire idéal",
)
LOBBY_SIGNALS = (
    # ZH
    "开启对局",
    "挑战随机对手",
    "真人对局",
    "挑战奥斯卡",
    "挑战好友",
    "开始对局",
    "对战记录",
    # EN
    "Start match",
    "LET’S PLAY",
    "LET'S PLAY",
    "Play Oscar",
    "Play a Person",
    "Play a Friend",
    "Match history",
    # FR
    "Commencer la partie",
    "C'EST PARTI",
    "C’EST PARTI",
    "Jouer contre Oscar",
    "Jouer contre quelqu'un",
    "Jouer contre quelqu’un",
    "Jouer contre un ami",
    "Historique des parties",
)
CHESS_TAB_LABELS = ("国际象棋对局", "Chess Matches", "Chess", "Parties d'échecs", "Parties d’échecs", "Échecs")
MODE_LABELS = {
    "random": (
        "挑战随机对手",
        "真人对局",
        "Play a Person",
        "Random opponent",
        "Random",
        "Jouer contre quelqu'un",
        "Jouer contre quelqu’un",
    ),
    "oscar": ("挑战奥斯卡", "和奥斯卡对局", "Play Oscar", "Oscar", "Jouer contre Oscar"),
}
START_MATCH_LABELS = (
    "开始对局",
    "Start match",
    "Play match",
    "LET’S PLAY",
    "LET'S PLAY",
    "Commencer la partie",
    "C'EST PARTI",
    "C’EST PARTI",
)
CANCEL_LABELS = ("取消", "Cancel", "Annuler")

# Daily Puzzle UI signals (ZH + EN + FR)
PUZZLE_HOME_SIGNALS = (
    "多儿每日谜题",
    "每日谜题",
    "Duo’s Daily Puzzle",
    "Duo's Daily Puzzle",
    "Daily Puzzle",
    "Problème du jour de Duo",
    "Problème du jour",
)
PUZZLE_START_LABELS = (
    "破解谜题",
    "Solve it",
    "Solve the puzzle",
    "Solve puzzle",
    "Start puzzle",
    "Play puzzle",
    "Résous le problème",
)
PUZZLE_REPLAY_LABELS = ("重来", "Replay", "Redo", "Play again", "Recommencer", "Rejouer")
PUZZLE_ACTIVE_SIGNALS = (
    "步内破解",
    "谜题时间",
    "破解谜题",
    "最佳着法",
    "Mate in",
    "Solve in",
    "Puzzle",
    "Best move",
    "Find the best",
    "Résous ce problème en",
    "Problème",
)
PUZZLE_SOLVED_SIGNALS = (
    "完美破解",
    "完美解决",
    "轻松碾压",
    "破解成功",
    "谜题已破解",
    "谜题已完成",
    "分享战绩",
    "太棒了！下次见",
    "正确！",
    "Puzzle solved",
    "Puzzle complete",
    "Solved!",
    "Perfect solve",
    "Crushed it",
    "Correct!",
    "Problème résolu",
    "Problème terminé",
    "Je gère",
    "Parfait !",
)
PUZZLE_RETRY_SIGNALS = (
    "再试一次",
    "再试试吧",
    "答错了",
    "不对",
    "有更好的走法",
    "Try again",
    "Not quite",
    "Incorrect",
    "Better move available",
    "Réessaie",
    "Pas tout à fait",
    "Un meilleur coup est possible",
)
PUZZLE_WHITE_HINTS = ("白方行棋", "白先", "White to move", "White's turn", "Aux blancs de jouer", "Trait aux blancs")
PUZZLE_BLACK_HINTS = ("黑方行棋", "黑先", "Black to move", "Black's turn", "Aux noirs de jouer", "Trait aux noirs")

# Safe post-game / post-puzzle progression buttons (explicitly excluding Share / Review / Rematch / Upsells)
POST_GAME_BUTTON_PRIORITIES = (
    # ZH
    "轻松碾压",
    "下一题",
    "继续",
    "打开宝箱",
    "领取宝箱",
    "我可以",
    "我能行",
    "真棒",
    "棒棒哒",
    "领取",
    "知道了",
    "好的",
    "好吧",
    "下一步",
    "跳过",
    "不要提醒",
    "稍后再说",
    "下次再说",
    "以后再说",
    "稍后选择",
    "稍后再看",
    "不，谢谢",
    "不了",
    "不用了",
    "算了吧",
    "放弃优惠",
    "关闭",
    # EN
    "Crushed it",
    "Continue",
    "Keep going",
    "Open chest",
    "Claim chest",
    "I can do it",
    "Yay,",
    "Nice,",
    "Nice one",
    "Claim",
    "Got it",
    "Done",
    "Awesome",
    "Next",
    "Skip",
    "Not now",
    "Maybe later",
    "Later",
    "No thanks",
    "Close",
    "Dismiss",
    # FR
    "Je gère",
    "Continuer",
    "Ouvrir le coffre",
    "Ouvrir mon coffre",
    "Je peux y arriver",
    "Je peux le faire",
    "Youpi,",
    "Super,",
    "Joli,",
    "Récupérer",
    "Ma récompense",
    "D'accord",
    "D’accord",
    "Suivant",
    "Passer",
    "Pas maintenant",
    "Plus tard",
    "Non merci",
    "Non, merci",
    "Ignorer l'offre",
    "Ignorer l’offre",
    "Fermer",
)
POST_GAME_AVOID = (
    # ZH — review / share / rematch / nudge / paid upsells / ad CTAs
    "复盘",
    "晒一晒",
    "晒一下",
    "分享战绩",
    "去分享",
    "分享",
    "再来一次",
    "重来",
    "提醒一下",
    "领取免费",
    "领取优惠",
    "领取体验",
    "用 super",
    "super duolingo",
    "duolingo max",
    "立即升级",
    "开启免费",
    "开始免费",
    "继续观看",
    "继续试玩",
    "下载",
    "安装",
    "了解详情",
    "查看详情",
    # EN
    "Review",
    "Share",
    "Show it off",
    "Tell the world",
    "Rematch",
    "Try again",
    "Replay",
    "Redo",
    "Nudge",
    "Claim free super",
    "Claim offer",
    "Skip ads",
    "Skip the ads",
    "Get super",
    "Try super",
    "Try max",
    "Start free",
    "Try free",
    "Try for",
    "Continue playing",
    "Download",
    "Install",
    "Learn more",
    # FR
    "Revoir",
    "Revois",
    "Partager",
    "Partage",
    "Dis-le",
    "Réessaie",
    "Recommencer",
    "Rejouer",
    "Réveiller",
    "Activer super",
    "Supprime les pubs",
    "profite de l'offre",
    "profite de l’offre",
    "Essaie pour",
    "Poursuivre la lecture",
    "Télécharger",
    "Installer",
)

# Third-party interstitial / video ad detection & safe top-corner skip/close rules
AD_SCREEN_SIGNALS = (
    "后可跳过",
    "秒后可跳过",
    "skip after",
    "passer après",
    "ads by",
    "google ads",
    "sponsored",
    "穿山甲",
    "优量汇",
    "快手联盟",
    "摇一摇",
    "扭一扭",
    "立即下载",
    "免费下载",
    "立即安装",
    "立即体验",
    "了解详情",
    "查看详情",
    "继续观看",
    "继续试玩",
    "open in app store",
    "app store",
    "download now",
    "install now",
)
AD_HOUSE_EXCEPTIONS = (
    "用 super 跳过广告",
    "skip ads with super",
    "supprime les pubs avec super",
    "可移除广告",
)
AD_COUNTDOWN_RE = re.compile(r"(\d+\s*[s秒]?\s*后|after\s*\d+|après\s*\d+|\b\d+\s*s\b)", re.I)
AD_SKIP_EXACT_LABELS = (
    "跳过",
    "跳过广告",
    "关闭",
    "关闭广告",
    "skip",
    "skip ad",
    "skip video",
    "close",
    "close ad",
    "dismiss",
    "passer",
    "fermer",
    "×",
    "✕",
    "✖",
    "x",
)
AD_STORE_SHEET_DONE_LABELS = ("完成", "done", "取消", "cancel", "fermer")

PROMO_LABEL_MAP = {
    "q": ("后", "皇后", "Queen", "Dame", "Reine"),
    "r": ("车", "城堡", "Rook", "Tour"),
    "b": ("象", "主教", "Bishop", "Fou"),
    "n": ("马", "骑士", "Knight", "Cavalier"),
}
PROMO_HEADER_SIGNALS = ("兵升变", "Pawn promotion", "Promote", "Promotion du pion", "Promotion")
# Verified against Duolingo iOS 1170x2532 promotion popover (error < 1px across all 4 icons)
PROMO_HORIZONTAL_OFFSETS = {"q": -1.33, "r": -0.38, "b": 0.54, "n": 1.50}
PROMO_VERTICAL_OFFSET_FROM_HEADER = 0.92

# OCR-only fallback button labels (excludes static toast headings like "真棒！" / "Awesome!" / "Super !")
POST_GAME_OCR_ACTION_PRIORITIES = (
    # ZH
    "轻松碾压",
    "下一题",
    "继续",
    "打开宝箱",
    "我可以",
    "我能行",
    "领取",
    "知道了",
    "好的",
    "下一步",
    "跳过",
    "不要提醒",
    "稍后再说",
    "下次再说",
    "不，谢谢",
    "不了",
    "不用了",
    "算了吧",
    "关闭",
    # EN
    "Crushed it",
    "Continue",
    "Open chest",
    "I can do it",
    "Claim",
    "Got it",
    "Next",
    "Skip",
    "Not now",
    "Maybe later",
    "No thanks",
    "Close",
    # FR
    "Je gère",
    "Continuer",
    "Ouvrir le coffre",
    "Je peux y arriver",
    "Récupérer",
    "D'accord",
    "D’accord",
    "Suivant",
    "Passer",
    "Pas maintenant",
    "Plus tard",
    "Non merci",
    "Non, merci",
    "Fermer",
)

COOLDOWN_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})")


def find_promotion_header(
    screen: ParsedScreen,
    board_y0: Optional[float] = None,
    board_size: Optional[float] = None,
):
    """Locate Duolingo's in-board promotion popover OCR title ('兵升变' / 'Promote').

    Strictly checks OCR items inside the vertical board band with short header text
    so lesson prompts above the board (e.g. '先捉双，再升变。') never false-trigger.
    """
    sh = screen.screen_h or 2532
    y_min = board_y0 if board_y0 is not None else sh * 0.30
    y_max = (board_y0 + board_size) if (board_y0 is not None and board_size is not None) else sh * 0.86
    for item in screen.ocr:
        txt = item.clean_text.strip()
        if not txt or len(txt) > 22:
            continue
        if not (y_min <= item.y <= y_max):
            continue
        low = txt.lower()
        if any(sig.lower() in low for sig in PROMO_HEADER_SIGNALS):
            return item
    return None


def is_ad_screen(screen: ParsedScreen) -> bool:
    """Return True when a third-party interstitial/video ad or App Store sheet is on screen."""
    # Never misclassify Duolingo's own lobby, active board, or Super house-ad screen
    if screen.find_element(START_MATCH_LABELS, role="button") is not None:
        return False
    if screen.contains_any(AD_HOUSE_EXCEPTIONS):
        return False
    if screen.contains_any(AD_SCREEN_SIGNALS):
        return True
    # Standalone short "广告" / "Ad" badge in top area without Duolingo chess controls
    sh = screen.screen_h or 2532
    has_duolingo_nav = (
        screen.find_element(CHESS_TAB_LABELS, role="button") is not None
        or screen.find_element(EXIT_MATCH_LABELS, role="button") is not None
    )
    if not has_duolingo_nav:
        for txt in screen.all_texts():
            t = txt.strip().lower()
            if t in ("广告", "ad", "ads", "publicité"):
                return True
        for item in screen.ocr:
            if item.y <= sh * 0.22 and item.clean_text.strip().lower() in ("广告", "ad", "ads"):
                return True
    return False


def select_ad_dismiss_button(screen: ParsedScreen) -> Optional[UIElement]:
    """Find ONLY a safe top-corner skip/close button on an ad screen; never tap ad body CTAs."""
    sh = screen.screen_h or 2532
    top_band_y = sh * 0.18

    def _is_safe_skip_label(raw_label: str) -> bool:
        lbl = strip_bidi(raw_label).strip().lower()
        if not lbl or len(lbl) > 12:
            return False
        if AD_COUNTDOWN_RE.search(lbl):
            return False
        if any(bad.lower() in lbl for bad in POST_GAME_AVOID):
            return False
        return lbl in AD_SKIP_EXACT_LABELS

    # 1) Accessibility close/skip buttons in the top band (never touch mid/bottom ad CTAs)
    for el in screen.elements:
        if el.role != "button" or el.disabled:
            continue
        if el.has_coords and el.y > top_band_y:
            continue
        if _is_safe_skip_label(el.clean_label):
            return el

    # 2) In-app StoreKit sheet (App Store overlay) top-bar "完成"/"Done"/"取消"
    if screen.contains_any(("app store", "立即下载", "免费下载", "获取", "install now")):
        for el in screen.elements:
            if el.role != "button" or el.disabled:
                continue
            if el.has_coords and el.y > sh * 0.14:
                continue
            if el.clean_label.strip().lower() in AD_STORE_SHEET_DONE_LABELS:
                return el

    # 3) Top-band OCR skip/close text (strictly y <= top_band_y so ad creative text is never tapped)
    for item in screen.ocr:
        if item.y > top_band_y:
            continue
        if _is_safe_skip_label(item.clean_text):
            return UIElement(ref=-1, role="ocr", label=item.text, x=item.x, y=item.y)

    return None


def detect_ui_state(screen: ParsedScreen) -> str:
    """Classify the current Duolingo screen into a coarse automation state."""
    if screen.contains_any(COOLDOWN_SIGNALS):
        return "COOLDOWN"

    has_exit = screen.find_element(EXIT_MATCH_LABELS, role="button") is not None
    has_start_match = screen.find_element(START_MATCH_LABELS, role="button") is not None
    if not has_exit and screen.contains_any(LOBBY_SIGNALS) and has_start_match:
        return "LOBBY"

    if is_ad_screen(screen):
        return "AD_SCREEN"

    if not has_exit and screen.contains_any(PUZZLE_HOME_SIGNALS):
        return "PUZZLE_HOME"

    has_puzzle_solved = screen.contains_any(PUZZLE_SOLVED_SIGNALS)
    if has_puzzle_solved:
        return "PUZZLE_SOLVED"

    if has_exit and screen.contains_any(PUZZLE_RETRY_SIGNALS):
        return "PUZZLE_RETRY"

    has_game_over = screen.contains_any(GAME_OVER_SIGNALS)
    has_continue = screen.find_element(CONTINUE_BUTTON_LABELS, role="button") is not None
    has_puzzle_active = screen.contains_any(PUZZLE_ACTIVE_SIGNALS)

    if has_exit and has_puzzle_active and not has_game_over and not has_continue:
        return "PUZZLE_ACTIVE"
    if has_exit and not has_game_over and not has_continue:
        return "MATCH_ACTIVE"
    if has_game_over or (has_exit and has_continue):
        return "GAME_OVER_OVERLAY"
    if screen.contains_any(MATCHMAKING_SIGNALS):
        return "MATCHMAKING"
    if select_post_game_button(screen) is not None:
        return "POST_GAME_DIALOG"
    if screen.find_element(CHESS_TAB_LABELS, role="button") is not None:
        return "DUOLINGO_OTHER_TAB"
    return "UNKNOWN"


def infer_puzzle_color_hint(screen: ParsedScreen) -> Optional[str]:
    """Read optional White/Black side-to-move hint from puzzle UI text."""
    if screen.contains_any(PUZZLE_WHITE_HINTS):
        return "w"
    if screen.contains_any(PUZZLE_BLACK_HINTS):
        return "b"
    return None


def extract_cooldown_seconds(screen: ParsedScreen) -> Optional[int]:
    """Parse remaining matchmaking cooldown (MM:SS) from Duolingo screen text."""
    for text in screen.all_texts():
        tl = text.lower()
        if "还剩" in text or "left" in tl or "wait" in tl or "restant" in tl or "patienter" in tl:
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
    """Pick the safest progression button on victory/XP/rank-up/leaderboard popups.

    Checks accessibility `button` elements first; if none match (e.g. Duolingo's
    custom-rendered rank-up modal where "继续" only appears in OCR), falls back
    to matching OCR items (returned with `ref=-1` to signal coordinate tapping).
    """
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
    for pat in POST_GAME_OCR_ACTION_PRIORITIES:
        pl = pat.lower()
        for item in screen.ocr:
            label = item.clean_text
            if not label:
                continue
            if any(bad.lower() in label.lower() for bad in POST_GAME_AVOID):
                continue
            if pl in label.lower():
                return UIElement(ref=-1, role="ocr", label=item.text, x=item.x, y=item.y)
    return None


def infer_game_outcome(screen: ParsedScreen, last_score: str) -> str:
    texts = screen.all_texts()
    text = strip_bidi("\n".join(texts) if texts else screen.raw_text)
    low = text.lower()

    # 1) Explicit wins (check opponent forfeit/timeout BEFORE self-loss substring matches)
    if any(
        k in low
        for k in (
            "你的对手认输",
            "对手认输",
            "你的对手弃局",
            "对手弃局",
            "你的对手已超时",
            "对手超时",
            "你的对手时间用尽",
            "时间到！搞定",
            "太太太丝滑",
            "简直了！丝滑",
            "你赢了",
            "胜利",
            "opponent resigned",
            "opponent quit",
            "opponent ran out of time",
            "opponent timed out",
            "clocked ’em",
            "clocked 'em",
            "smooooth",
            "very slick",
            "you won",
            "you checkmated",
            "adversaire a abandonné",
            "adversaire a quitté",
            "temps est écoulé pour ton adversaire",
            "adversaire en pls",
            "tu as gagné",
            "tu as remporté",
            "tu as fait échec et mat",
            "joliii",
        )
    ):
        return "win"

    # 2) Explicit losses (check checkmated/timeout/resigned BEFORE generic 'checkmate'/'将杀')
    if any(
        k in low
        for k in (
            "你超时了",
            "你已超时",
            "超时了",
            "超时！",
            "你被将杀",
            "被将杀",
            "奥斯卡将杀成功",
            "你认输",
            "已认输",
            "这局认输了",
            "认输了",
            "你输了",
            "输得很有风采",
            "下回再战",
            "you took too long",
            "you ran out of time",
            "outta time",
            "clocked.",
            "timeout",
            "you were checkmated",
            "you got checkmated",
            "oscar checkmated you",
            "match resigned",
            "you resigned",
            "you lost",
            "lost with style",
            "come back for another match",
            "tu as mis trop de temps",
            "le temps est écoulé",
            "temps écoulé",
            "en pls",
            "ton adversaire a fait échec et mat",
            "oscar a fait échec et mat",
            "partie abandonnée",
            "abandon",
            "tu as perdu",
            "perdu avec style",
            "reviens vite pour une autre partie",
        )
    ):
        return "loss"

    # 3) Draws & canceled matches
    if any(
        k in low
        for k in (
            "这局和了",
            "和了？",
            "平局",
            "和棋",
            "和局",
            "逼和",
            "僵局",
            "此对局已取消",
            "that's a draw",
            "that’s a draw",
            "it's a draw",
            "it’s a draw",
            "drawn?",
            "draws aren",
            "stalemate",
            "match has been canceled",
            "c'est une nulle",
            "c’est une nulle",
            "match nul",
            "une nulle",
            "égalité",
            "pat !",
            "pat\xa0!",
            "c'est un pat",
            "c’est un pat",
            "partie a été annulée",
        )
    ) or re.search(r"\b(draw|nulle)\b", low):
        return "draw"

    # 4) Generic checkmate / win
    if any(k in low for k in ("将杀", "赢", "checkmate", "échec et mat")):
        return "win"
    if "输" in text:
        return "loss"
    if last_score.startswith("mate -"):
        return "loss"
    if last_score.startswith("mate "):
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
        puzzle_fen: Optional[str] = None,
        puzzle_color: Optional[str] = None,
        replay_puzzle: bool = False,
        init_moves: Optional[List[str]] = None,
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
        self.puzzle_fen = puzzle_fen
        self.puzzle_color = puzzle_color
        self.replay_puzzle = replay_puzzle
        self.init_moves = list(init_moves or [])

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

    def _tap_promotion_choice(
        self,
        promo_piece: str,
        screen: ParsedScreen,
        fallback_xy: Optional[Tuple[int, int]] = None,
        geometry: Optional[BoardGeometry] = None,
    ) -> Optional[ToolResult]:
        """Tap the requested piece in Duolingo's horizontal promotion popover."""
        piece = promo_piece.lower()
        sh = self.screen_h or screen.screen_h or 2532
        board_y0_scr = geometry.y0 * geometry.scale_y if geometry is not None else self.board_y0
        board_sz_scr = geometry.board_size * geometry.scale_x if geometry is not None else None
        y_min = board_y0_scr if board_y0_scr is not None else sh * 0.30
        y_max = (board_y0_scr + board_sz_scr) if (board_y0_scr is not None and board_sz_scr is not None) else sh * 0.86

        # Layer 1: In-board accessibility button (if exposed by future Duolingo versions)
        pats = PROMO_LABEL_MAP.get(piece, ("后", "Queen"))
        for el in screen.elements:
            if el.role != "button" or el.disabled or not (y_min <= el.y <= y_max):
                continue
            lbl = el.clean_label.lower()
            if any(p.lower() in lbl for p in pats):
                self.log(f"Promotion picker button found: '{el.clean_label}' @{el.x},{el.y}")
                return self.pinky.tap(ref=el.ref, settle_ms=350, intent=f"Promote to {piece.upper()}")

        # Layer 2: Anchor directly on live OCR popover title ('兵升变' / 'Promote') inside the board
        sw = self.screen_w or screen.screen_w or 1170
        sq_screen = (board_sz_scr / 8.0) if board_sz_scr else (sw / 8.0)
        header = find_promotion_header(screen, board_y0=board_y0_scr, board_size=board_sz_scr)
        if header is not None:
            x_off = PROMO_HORIZONTAL_OFFSETS.get(piece, -1.33)
            tx = max(10, min(sw - 10, int(round(header.x + x_off * sq_screen))))
            ty = max(10, min(sh - 10, int(round(header.y + PROMO_VERTICAL_OFFSET_FROM_HEADER * sq_screen))))
            self.log(
                f"Promotion popover OCR '{header.clean_text}' @{header.x},{header.y} -> tapping {piece.upper()} at ({tx}, {ty})"
            )
            return self.pinky.tap(x=tx, y=ty, settle_ms=350, intent=f"Promote to {piece.upper()}")

        # Layer 3: Verified geometric fallback coordinate
        if fallback_xy is not None:
            self.log(f"Tapping promotion fallback coordinate for {piece.upper()} at {fallback_xy}")
            return self.pinky.tap(
                x=fallback_xy[0],
                y=fallback_xy[1],
                settle_ms=350,
                intent=f"Promote to {piece.upper()}",
            )
        return None

    def execute_move(
        self,
        res: StepResult,
        ply_label: str,
        geometry: Optional[BoardGeometry] = None,
    ) -> ToolResult:
        """Execute a computed move on the phone using drag or double-tap (+ verified promotion)."""
        assert res.best_move and res.from_xy and res.to_xy
        bm = res.best_move
        intent = f"Play {ply_label} {bm} ({res.score or 'book'})"

        if self.dry_run:
            self.log(f"[DRY-RUN] Would {res.gesture} {bm} {res.from_xy} -> {res.to_xy}")
            return ToolResult(text="", images=[], is_error=False, raw={})

        self._apply_human_delay()
        is_promo = len(bm) == 5

        if res.gesture == "drag":
            tr = self.pinky.drag(
                res.from_xy,
                res.to_xy,
                duration_ms=150,
                hold_ms=0,
                pause_ms=50,
                settle_ms=350 if is_promo else 150,
                intent=intent,
            )
        else:
            tr = self.pinky.batch(
                [
                    {"tool": "tap", "x": res.from_xy[0], "y": res.from_xy[1], "settle_ms": 0},
                    {"tool": "tap", "x": res.to_xy[0], "y": res.to_xy[1], "settle_ms": 350 if is_promo else 150},
                ],
                intent=intent,
            )

        # Handle pawn promotion selector with live OCR anchoring + dismissal verification
        if is_promo:
            promo_piece = bm[4].lower()
            board_y0_scr = geometry.y0 * geometry.scale_y if geometry is not None else self.board_y0
            board_sz_scr = geometry.board_size * geometry.scale_x if geometry is not None else None
            screen = tr.parsed_screen()
            self._update_screen_size(screen)

            # Wait up to 2 short observations for the promotion popover to render
            header = find_promotion_header(screen, board_y0=board_y0_scr, board_size=board_sz_scr)
            for wait_ms in (450, 600):
                if header is not None:
                    break
                obs = self.pinky.observe(ocr=True, wait_ms=wait_ms)
                screen = obs.parsed_screen()
                self._update_screen_size(screen)
                header = find_promotion_header(screen, board_y0=board_y0_scr, board_size=board_sz_scr)

            promo_tr = self._tap_promotion_choice(
                promo_piece, screen, fallback_xy=res.promo_xy, geometry=geometry
            )
            if promo_tr is not None:
                tr = promo_tr
                # Verify popover actually dismissed; retry once if it stayed open
                verify_obs = self.pinky.observe(ocr=True, wait_ms=350)
                v_screen = verify_obs.parsed_screen()
                self._update_screen_size(v_screen)
                if find_promotion_header(v_screen, board_y0=board_y0_scr, board_size=board_sz_scr) is not None:
                    self.log(f"Promotion popover still open after tap — retrying {promo_piece.upper()}...")
                    retry_tr = self._tap_promotion_choice(
                        promo_piece, v_screen, fallback_xy=res.promo_xy, geometry=geometry
                    )
                    if retry_tr is not None:
                        tr = retry_tr

        return tr

    def _tap_ui_target(self, target: UIElement, intent: str, settle_ms: Optional[int] = None) -> ToolResult:
        if target.ref >= 0:
            return self.pinky.tap(ref=target.ref, settle_ms=settle_ms, intent=intent)
        return self.pinky.tap(x=target.x, y=target.y, settle_ms=settle_ms, intent=intent)

    def ensure_in_chess_lobby(self, max_steps: int = 28) -> ParsedScreen:
        """Launch Duolingo, dismiss popups/ads safely, and navigate to the Chess match lobby."""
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
            if state == "AD_SCREEN":
                ad_btn = select_ad_dismiss_button(screen)
                if ad_btn:
                    self.log(f"Skipping/closing ad via safe top button '{ad_btn.clean_label}'...")
                    tr = self._tap_ui_target(ad_btn, intent=f"Close ad: {ad_btn.clean_label}")
                    screen = tr.parsed_screen()
                    self._update_screen_size(screen)
                    continue
                self.log("Ad playing / countdown active — waiting safely without clicking ad body...")
                time.sleep(2.0)
                tr = self.pinky.observe(ocr=True)
                screen = tr.parsed_screen()
                self._update_screen_size(screen)
                continue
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
                    tr = self._tap_ui_target(btn, intent=f"Tap {btn.clean_label}")
                    screen = tr.parsed_screen()
                    self._update_screen_size(screen)
                    continue
            # Otherwise wait briefly and re-observe
            tr = self.pinky.observe(wait_ms=1500)
            next_screen = tr.parsed_screen()
            if next_screen.elements:
                screen = next_screen
            elif "no change" not in next_screen.raw_text.lower():
                screen = next_screen
            self._update_screen_size(screen)

        return screen

    def start_match_from_lobby(self, lobby_screen: ParsedScreen) -> Tuple[str, ParsedScreen]:
        """Select opponent mode, tap Start Match, and wait for board or cooldown."""
        mode_patterns = MODE_LABELS.get(self.mode, MODE_LABELS["random"])
        mode_btn = lobby_screen.find_element(mode_patterns, role="button")
        if mode_btn and not mode_btn.selected:
            self.log(f"Selecting mode '{mode_btn.clean_label}'...")
            tr = self.pinky.tap(ref=mode_btn.ref, intent=f"Select {self.mode} mode")
            after_tap = tr.parsed_screen()
            self._update_screen_size(after_tap)
            if after_tap.find_element(START_MATCH_LABELS, role="button"):
                lobby_screen = after_tap
            else:
                # Pinky tap may return only changed lines; refresh full screen if start button omitted.
                obs = self.pinky.observe()
                lobby_screen = obs.parsed_screen()
                self._update_screen_size(lobby_screen)

        start_btn = lobby_screen.find_element(START_MATCH_LABELS, role="button")
        if not start_btn:
            obs = self.pinky.observe()
            lobby_screen = obs.parsed_screen()
            self._update_screen_size(lobby_screen)
            start_btn = lobby_screen.find_element(START_MATCH_LABELS, role="button")
        if not start_btn:
            raise RuntimeError("Could not find '开始对局' / 'Start match' button in lobby")

        self.log(f"Starting {self.mode} match via '{start_btn.clean_label}'...")
        screen = lobby_screen
        for attempt in range(1, 4):
            if attempt == 1 or not start_btn.has_coords:
                tr = self.pinky.tap(ref=start_btn.ref, settle_ms=600, intent="Start chess match")
            else:
                self.log(
                    f"Start match tap attempt {attempt} (retrying via coords @{start_btn.x},{start_btn.y})..."
                )
                tr = self.pinky.tap(
                    x=start_btn.x,
                    y=start_btn.y,
                    settle_ms=600,
                    intent="Start chess match (coordinate retry)",
                )

            if self.verbose:
                first_line = tr.text.splitlines()[0] if tr.text else "<empty>"
                self.log(f"Start tap #{attempt} result: {first_line}")

            after = tr.parsed_screen()
            if after.elements:
                screen = after
            elif "no change" not in tr.text.lower() and not tr.is_error:
                # Action may have transitioned to matchmaking or board without returning full tree
                screen = self.pinky.observe().parsed_screen()
            else:
                # Tap failed/no-op; refresh lobby screen and retry
                screen = self.pinky.observe().parsed_screen()

            self._update_screen_size(screen)
            st = detect_ui_state(screen)
            if st == "COOLDOWN":
                return "COOLDOWN", screen
            if st == "MATCH_ACTIVE":
                return "MATCH_ACTIVE", screen
            if st != "LOBBY":
                break
            refreshed_btn = screen.find_element(START_MATCH_LABELS, role="button")
            if refreshed_btn:
                start_btn = refreshed_btn

        if detect_ui_state(screen) == "LOBBY":
            return "LOBBY", screen

        # Wait up to 35s for match board ("退出"/Quit/Quitter) or cooldown notice (Pinky max 10 items in `any`)
        wait_any = [
            "退出",
            "Quit",
            "Quitter",
            "Resign",
            "Abandonner",
            "弃局",
            "abandoned",
            "abandonné",
            "unavailable",
            "disponibles",
        ]
        tr = self.pinky.wait_for(
            any_texts=wait_any,
            timeout_ms=35000,
        )
        screen = tr.parsed_screen()
        if not screen.elements:
            screen = self.pinky.observe().parsed_screen()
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
        tracker = GameTracker(
            self.engine,
            color=self.puzzle_color or "w",
            moves=list(self.init_moves) if already_in_match and self.init_moves else None,
            move_mode=self.move_mode,
        )
        last_score = ""
        ambiguous_streak = 0
        synced = bool(already_in_match and self.init_moves)
        match_enter_ts = time.monotonic()
        if synced:
            self.log(
                f"Game #{game_index} resuming mid-game as {tracker.color.upper()} with {len(tracker.moves)} pre-loaded plies"
            )

        # Sync opening quickly (0..1.5s) so neither White nor Black ever approaches 20s timeout
        unknown_streak = 0
        while not synced and not self.stop_requested:
            tr = self.pinky.observe(screenshot=True, wait_ms=600)
            screen = tr.parsed_screen()
            self._update_screen_size(screen)
            ui_state = detect_ui_state(screen)
            if ui_state != "MATCH_ACTIVE":
                if ui_state == "UNKNOWN" and unknown_streak < 3:
                    unknown_streak += 1
                    continue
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
            unknown_streak = 0

            # If Duolingo's pawn-promotion popover is still open on screen, resolve it directly
            b_y0 = tracker.geometry.y0 * tracker.geometry.scale_y if tracker.geometry else self.board_y0
            b_sz = tracker.geometry.board_size * tracker.geometry.scale_x if tracker.geometry else None
            if find_promotion_header(screen, board_y0=b_y0, board_size=b_sz) is not None:
                last_mv = tracker.moves[-1] if tracker.moves else ""
                promo_piece = last_mv[4] if len(last_mv) == 5 else "q"
                fallback_xy = (
                    tracker.geometry.promotion_choice_screen_xy(last_mv[2:4], promo_piece, tracker.color)
                    if tracker.geometry and len(last_mv) >= 4
                    else None
                )
                self._tap_promotion_choice(
                    promo_piece, screen, fallback_xy=fallback_xy, geometry=tracker.geometry
                )
                continue

            im = tr.first_image()
            if im is None:
                if self.verbose:
                    self.log(f"#{game_index}: observe returned no screenshot ({tr.text.splitlines()[0] if tr.text else 'empty'})")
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
                self.execute_move(res, "move 1", geometry=tracker.geometry)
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
                self.log(f"#{game_index} Opening AMBIGUOUS ({ambiguous_streak}): {res.details}")
                # Emergency Black move-1 timeout protection: if > 9s elapsed as Black, fire 1...e6 if syncable!
                if tracker.color == "b" and (time.monotonic() - match_enter_ts) > 9.0 and tracker.geometry:
                    b_res = tracker.sync_black_move1(im, "e7e6")
                    if b_res.from_xy and b_res.to_xy:
                        self.log("Opening ambiguous > 9s as Black — firing emergency 1...e6!")
                        self.execute_move(b_res, "emergency 1...e6")
                        synced = True
                        continue
                # Self-heal opening via full FEN recognition if sync_opening stays ambiguous
                if ambiguous_streak >= 2:
                    rec_res = tracker.recover_from_board(im, movetime_ms=self.movetime_ms)
                    if rec_res.status == "OK":
                        synced = True
                        last_score = rec_res.score
                        self.log(
                            f"#{game_index} Opening self-healed ({rec_res.details}) -> play "
                            f"{rec_res.best_move} ({rec_res.gesture}, {rec_res.score})"
                        )
                        self.execute_move(rec_res, "recovered move", geometry=tracker.geometry)
                        continue
                    if rec_res.status == "WAIT":
                        synced = True
                        self.log(f"#{game_index} Opening self-healed ({rec_res.details}); waiting for opponent...")
                        continue
                time.sleep(0.6)

        # Main move loop
        ambiguous_streak = 0
        wait_streak = 0
        unknown_streak = 0
        while not self.stop_requested:
            poll_wait = 1100 if wait_streak < 3 else 1800
            tr = self.pinky.observe(screenshot=True, wait_ms=poll_wait)
            screen = tr.parsed_screen()
            self._update_screen_size(screen)
            ui_state = detect_ui_state(screen)

            if ui_state != "MATCH_ACTIVE":
                if ui_state == "UNKNOWN" and unknown_streak < 3:
                    unknown_streak += 1
                    continue
                if (
                    ui_state == "GAME_OVER_OVERLAY"
                    and screen.find_element(GAME_OVER_END_BUTTON_LABELS, role="button") is None
                    and unknown_streak < 2
                ):
                    unknown_streak += 1
                    if self.verbose:
                        self.log(f"#{game_index}: ignoring transient GAME_OVER_OVERLAY without end buttons: {screen.all_texts()[:6]}")
                    continue
                self.engine.stop_ponder()
                outcome = infer_game_outcome(screen, last_score)
                if self.verbose:
                    self.log(f"#{game_index} end screen texts: {screen.all_texts()[:8]}")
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
            unknown_streak = 0

            # If Duolingo's pawn-promotion popover is still open on screen, resolve it directly
            b_y0 = tracker.geometry.y0 * tracker.geometry.scale_y if tracker.geometry else self.board_y0
            b_sz = tracker.geometry.board_size * tracker.geometry.scale_x if tracker.geometry else None
            if find_promotion_header(screen, board_y0=b_y0, board_size=b_sz) is not None:
                last_mv = tracker.moves[-1] if tracker.moves else ""
                promo_piece = last_mv[4] if len(last_mv) == 5 else "q"
                fallback_xy = (
                    tracker.geometry.promotion_choice_screen_xy(last_mv[2:4], promo_piece, tracker.color)
                    if tracker.geometry and len(last_mv) >= 4
                    else None
                )
                self._tap_promotion_choice(
                    promo_piece, screen, fallback_xy=fallback_xy, geometry=tracker.geometry
                )
                continue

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
                self.execute_move(res, f"move {ply_no}", geometry=tracker.geometry)
                if self.ponder and res.ponder_move:
                    self.engine.start_ponder(
                        tracker.moves, res.ponder_move, movetime_ms=max(250, self.movetime_ms * 2)
                    )
                continue

            if res.status == "RETRY_LAST":
                wait_streak = 0
                ambiguous_streak = 0
                self.log(f"#{game_index}: previous move {res.best_move} did not register — retrying via double-tap")
                self.execute_move(res, "retry", geometry=tracker.geometry)
                continue

            if res.status == "GAME_OVER":
                self.engine.stop_ponder()
                self.log(f"#{game_index}: Stockfish reports no legal moves (opp={res.opp_move}); awaiting end screen...")
                time.sleep(1.5)
                continue

            # AMBIGUOUS: tolerate 1 brief slide-animation frame, then self-heal and KEEP PLAYING
            ambiguous_streak += 1
            self._maybe_save_debug(f"g{game_index}_step_amb_{ambiguous_streak}", tr)
            self.log(f"#{game_index} AMBIGUOUS ({ambiguous_streak}): {res.details}")
            if ambiguous_streak >= 2:
                self.engine.stop_ponder()
                rec_res = tracker.recover_from_board(im, movetime_ms=self.movetime_ms)
                if rec_res.status == "OK":
                    ambiguous_streak = 0
                    wait_streak = 0
                    last_score = rec_res.score
                    self.log(
                        f"#{game_index} SELF-HEALED ({rec_res.details}) -> play "
                        f"{rec_res.best_move} ({rec_res.gesture}, {rec_res.score})"
                    )
                    self.execute_move(rec_res, "recovered move", geometry=tracker.geometry)
                    if self.ponder and rec_res.ponder_move:
                        self.engine.start_ponder(
                            tracker.moves,
                            rec_res.ponder_move,
                            movetime_ms=max(250, self.movetime_ms * 2),
                            start_fen=tracker.start_fen,
                        )
                    continue
                if rec_res.status == "WAIT":
                    ambiguous_streak = 0
                    wait_streak = 0
                    self.log(f"#{game_index} SELF-HEALED ({rec_res.details}); waiting for opponent...")
                    continue
                self.log(f"#{game_index} Recovery retry pending: {rec_res.details}")
                time.sleep(0.8)

        self.engine.stop_ponder()
        return GameRecord(
            index=game_index,
            color=tracker.color,
            outcome="cancelled",
            plies=len(tracker.moves),
            moves=list(tracker.moves),
            duration_sec=time.monotonic() - t0,
        )

    def dismiss_post_game_to_lobby(self, max_taps: int = 24) -> None:
        """Click through victory/rank/leaderboard/reward popups and skip ads safely until back in lobby."""
        for _ in range(max_taps):
            if self.stop_requested:
                return
            tr = self.pinky.observe(wait_ms=800, ocr=True)
            screen = tr.parsed_screen()
            self._update_screen_size(screen)
            if screen.bundle_id and screen.bundle_id != DUOLINGO_BUNDLE_ID:
                self.log(f"Unexpected app '{screen.bundle_id}' (possible ad redirect) — returning to Duolingo...")
                self.pinky.launch(DUOLINGO_BUNDLE_ID, intent="Return to Duolingo from ad")
                continue
            state = detect_ui_state(screen)
            if state == "LOBBY":
                return
            if state == "AD_SCREEN":
                ad_btn = select_ad_dismiss_button(screen)
                if ad_btn:
                    self.log(f"Ad dismiss tap: '{ad_btn.clean_label}'")
                    self._tap_ui_target(ad_btn, intent=f"Close ad: {ad_btn.clean_label}")
                    continue
                self.log("Waiting for ad countdown to finish (not tapping ad creative)...")
                time.sleep(2.0)
                continue
            btn = select_post_game_button(screen)
            if btn:
                self.log(f"Post-game tap: '{btn.clean_label}'")
                self._tap_ui_target(btn, intent=f"Post-game: {btn.clean_label}")
                continue
            time.sleep(0.8)

    def ensure_in_daily_puzzle(self, max_steps: int = 10) -> Tuple[str, ParsedScreen]:
        """Navigate from Daily Puzzle calendar/lobby into an active daily puzzle board."""
        tr = self.pinky.observe()
        screen = tr.parsed_screen()
        self._update_screen_size(screen)

        if screen.bundle_id and screen.bundle_id != DUOLINGO_BUNDLE_ID:
            self.log(f"Switching to Duolingo ({DUOLINGO_BUNDLE_ID})...")
            tr = self.pinky.launch(DUOLINGO_BUNDLE_ID, intent="Open Duolingo for Daily Puzzle")
            screen = tr.parsed_screen()
            self._update_screen_size(screen)

        for _ in range(max_steps):
            if self.stop_requested:
                break
            state = detect_ui_state(screen)
            if state in ("PUZZLE_ACTIVE", "MATCH_ACTIVE"):
                return state, screen
            if state == "PUZZLE_HOME":
                start_btn = screen.find_element(PUZZLE_START_LABELS, role="button")
                if start_btn:
                    self.log(f"Opening daily puzzle via '{start_btn.clean_label}'...")
                    tr = self.pinky.tap(ref=start_btn.ref, settle_ms=1000, intent="Open daily chess puzzle")
                    screen = tr.parsed_screen()
                    self._update_screen_size(screen)
                    # Wait briefly for puzzle board ("退出") to render
                    wtr = self.pinky.wait_for(any_texts=list(EXIT_MATCH_LABELS), timeout_ms=10000)
                    screen = wtr.parsed_screen()
                    self._update_screen_size(screen)
                    continue
                replay_btn = screen.find_element(PUZZLE_REPLAY_LABELS, role="button")
                if replay_btn:
                    if not self.replay_puzzle:
                        self.log("Today's daily puzzle is already solved (pass --replay-puzzle to replay).")
                        return "ALREADY_SOLVED", screen
                    self.log(f"Replaying daily puzzle via '{replay_btn.clean_label}'...")
                    tr = self.pinky.tap(ref=replay_btn.ref, settle_ms=1000, intent="Replay daily chess puzzle")
                    screen = tr.parsed_screen()
                    self._update_screen_size(screen)
                    wtr = self.pinky.wait_for(any_texts=list(EXIT_MATCH_LABELS), timeout_ms=10000)
                    screen = wtr.parsed_screen()
                    self._update_screen_size(screen)
                    continue
                return state, screen
            if state in ("PUZZLE_SOLVED", "GAME_OVER_OVERLAY", "POST_GAME_DIALOG"):
                btn = select_post_game_button(screen)
                if btn:
                    self.log(f"Dismissing overlay via '{btn.clean_label}'...")
                    tr = self.pinky.tap(ref=btn.ref, intent=f"Tap {btn.clean_label}")
                    screen = tr.parsed_screen()
                    self._update_screen_size(screen)
                    continue
            # Try opening Daily Puzzle directly if visible on current screen
            entry_btn = screen.find_element(PUZZLE_HOME_SIGNALS + PUZZLE_START_LABELS, role="button")
            if entry_btn:
                self.log(f"Navigating to daily puzzle via '{entry_btn.clean_label}'...")
                tr = self.pinky.tap(ref=entry_btn.ref, intent="Open daily puzzle entry")
                screen = tr.parsed_screen()
                self._update_screen_size(screen)
                continue
            if state == "DUOLINGO_OTHER_TAB":
                tab = screen.find_element(CHESS_TAB_LABELS, role="button")
                if tab:
                    self.log("Navigating to Duolingo Chess tab...")
                    tr = self.pinky.tap(ref=tab.ref, intent="Open Duolingo Chess tab")
                    screen = tr.parsed_screen()
                    self._update_screen_size(screen)
                    continue
            tr = self.pinky.observe(wait_ms=1200)
            next_screen = tr.parsed_screen()
            if next_screen.elements or "no change" not in next_screen.raw_text.lower():
                screen = next_screen
            self._update_screen_size(screen)

        return detect_ui_state(screen), screen

    def dismiss_post_puzzle_to_home(self, max_taps: int = 8) -> str:
        """Click through puzzle completion overlays (e.g. 轻松碾压！/继续) until home, lobby, or next puzzle."""
        last_state = "UNKNOWN"
        for _ in range(max_taps):
            if self.stop_requested:
                return last_state
            tr = self.pinky.observe(wait_ms=800)
            screen = tr.parsed_screen()
            self._update_screen_size(screen)
            state = detect_ui_state(screen)
            last_state = state
            if state in ("PUZZLE_HOME", "LOBBY", "PUZZLE_ACTIVE", "MATCH_ACTIVE", "DUOLINGO_OTHER_TAB"):
                return state
            btn = select_post_game_button(screen)
            if btn:
                self.log(f"Post-puzzle tap: '{btn.clean_label}'")
                self._tap_ui_target(btn, intent=f"Post-puzzle: {btn.clean_label}")
                continue
            time.sleep(0.7)
        return last_state

    def play_daily_puzzle(self, puzzle_index: int = 1) -> GameRecord:
        """Enter and solve an arbitrary-length Duolingo Daily Puzzle using Stockfish.

        Works generically for any move count (1, 2, 3, 4+ moves; mate or tactical
        material win) by recognizing the starting FEN, playing Stockfish's best line,
        and matching each opponent reply via `GameTracker.step()` until solved.
        """
        t0 = time.monotonic()
        self.engine.new_game()

        entry_state, screen = self.ensure_in_daily_puzzle()
        if entry_state == "ALREADY_SOLVED":
            return GameRecord(
                index=puzzle_index,
                color="?",
                outcome="already_solved",
                plies=0,
                duration_sec=time.monotonic() - t0,
                note="daily puzzle already solved today",
            )
        if entry_state not in ("PUZZLE_ACTIVE", "MATCH_ACTIVE"):
            return GameRecord(
                index=puzzle_index,
                color="?",
                outcome="aborted",
                plies=0,
                duration_sec=time.monotonic() - t0,
                note=f"could_not_enter_puzzle:{entry_state}",
            )

        puzzle_movetime = max(400, self.movetime_ms)
        tracker = GameTracker(self.engine, move_mode=self.move_mode)
        synced = False
        ambiguous_streak = 0

        # Step 1: Calibrate board, recognize arbitrary puzzle FEN, and play move 1
        while not synced and not self.stop_requested:
            tr = self.pinky.observe(screenshot=True, ocr=True, wait_ms=900)
            screen = tr.parsed_screen()
            self._update_screen_size(screen)
            ui_state = detect_ui_state(screen)
            if ui_state in ("PUZZLE_SOLVED", "POST_GAME_DIALOG", "GAME_OVER_OVERLAY", "PUZZLE_HOME"):
                self.dismiss_post_puzzle_to_home()
                return GameRecord(
                    index=puzzle_index,
                    color=tracker.color,
                    outcome="win",
                    plies=len(tracker.moves),
                    moves=list(tracker.moves),
                    duration_sec=time.monotonic() - t0,
                    note=f"solved_immediately:{ui_state}",
                )

            im = tr.first_image()
            if im is None:
                continue

            color_override = self.puzzle_color or infer_puzzle_color_hint(screen)
            res = tracker.sync_puzzle(
                im,
                movetime_ms=puzzle_movetime,
                fen_override=self.puzzle_fen,
                color_override=color_override,
                screen_w=self.screen_w,
                screen_h=self.screen_h,
                y0_override=self.board_y0,
            )
            if tracker.geometry and self.verbose:
                self.log(f"Puzzle board geometry: {tracker.geometry.to_dict()}")

            if res.status == "OK":
                synced = True
                self.log(
                    f"Puzzle #{puzzle_index} synced as {res.color.upper()} | "
                    f"play {res.best_move} ({res.gesture}, {res.score or 'eval'}) | {res.details}"
                )
                self.execute_move(res, "puzzle move 1", geometry=tracker.geometry)
                if self.dry_run:
                    return GameRecord(
                        index=puzzle_index,
                        color=tracker.color,
                        outcome="dry_run",
                        plies=len(tracker.moves),
                        moves=list(tracker.moves),
                        duration_sec=time.monotonic() - t0,
                        note=res.details,
                    )
                if self.ponder and res.ponder_move:
                    self.engine.start_ponder(
                        tracker.moves,
                        res.ponder_move,
                        movetime_ms=max(300, puzzle_movetime),
                        start_fen=tracker.start_fen,
                    )
            else:
                ambiguous_streak += 1
                self._maybe_save_debug(f"p{puzzle_index}_sync_amb_{ambiguous_streak}", tr)
                self.log(f"Puzzle #{puzzle_index} sync AMBIGUOUS ({ambiguous_streak}/3): {res.details}")
                if ambiguous_streak >= 3:
                    return GameRecord(
                        index=puzzle_index,
                        color=tracker.color,
                        outcome="ambiguous",
                        plies=len(tracker.moves),
                        moves=list(tracker.moves),
                        duration_sec=time.monotonic() - t0,
                        note=res.details,
                    )

        # Step 2: Generic reply loop for ANY puzzle move count (1, 2, 3, 4+ moves)
        ambiguous_streak = 0
        wait_streak = 0
        retry_streak = 0
        flipped_orientation = False
        while not self.stop_requested:
            poll_wait = 900 if wait_streak < 3 else 1400
            tr = self.pinky.observe(screenshot=True, wait_ms=poll_wait)
            screen = tr.parsed_screen()
            self._update_screen_size(screen)
            ui_state = detect_ui_state(screen)

            if ui_state in ("PUZZLE_SOLVED", "POST_GAME_DIALOG", "GAME_OVER_OVERLAY", "PUZZLE_HOME"):
                self.engine.stop_ponder()
                self.log(
                    f"Puzzle #{puzzle_index} solved in {len(tracker.moves)} plies "
                    f"[{time.monotonic() - t0:.1f}s] (ui={ui_state})"
                )
                self.dismiss_post_puzzle_to_home()
                return GameRecord(
                    index=puzzle_index,
                    color=tracker.color,
                    outcome="win",
                    plies=len(tracker.moves),
                    moves=list(tracker.moves),
                    duration_sec=time.monotonic() - t0,
                    note=f"fen={tracker.start_fen}",
                )

            if ui_state == "PUZZLE_RETRY":
                self.engine.stop_ponder()
                self._maybe_save_debug(f"p{puzzle_index}_wrong_move", tr)
                self.log(f"Puzzle #{puzzle_index}: Duolingo flagged a wrong move; stopping cleanly.")
                return GameRecord(
                    index=puzzle_index,
                    color=tracker.color,
                    outcome="aborted",
                    plies=len(tracker.moves),
                    moves=list(tracker.moves),
                    duration_sec=time.monotonic() - t0,
                    note=f"wrong_move_prompt fen={tracker.start_fen}",
                )

            # Resolve an open promotion popover inside the board before classifying squares
            b_y0 = tracker.geometry.y0 * tracker.geometry.scale_y if tracker.geometry else self.board_y0
            b_sz = tracker.geometry.board_size * tracker.geometry.scale_x if tracker.geometry else None
            if find_promotion_header(screen, board_y0=b_y0, board_size=b_sz) is not None:
                last_mv = tracker.moves[-1] if tracker.moves else ""
                promo_piece = last_mv[4] if len(last_mv) == 5 else "q"
                fallback_xy = (
                    tracker.geometry.promotion_choice_screen_xy(last_mv[2:4], promo_piece, tracker.color)
                    if tracker.geometry and len(last_mv) >= 4
                    else None
                )
                self._tap_promotion_choice(
                    promo_piece, screen, fallback_xy=fallback_xy, geometry=tracker.geometry
                )
                continue

            im = tr.first_image()
            if im is None:
                continue

            res = tracker.step(im, movetime_ms=puzzle_movetime)

            if res.status == "WAIT":
                wait_streak += 1
                ambiguous_streak = 0
                # If puzzle already finished without a text banner after long wait, re-check OCR
                if wait_streak >= 8:
                    ocr_tr = self.pinky.observe(ocr=True, wait_ms=500)
                    ocr_state = detect_ui_state(ocr_tr.parsed_screen())
                    if ocr_state in ("PUZZLE_SOLVED", "POST_GAME_DIALOG", "GAME_OVER_OVERLAY", "PUZZLE_HOME"):
                        self.engine.stop_ponder()
                        self.dismiss_post_puzzle_to_home()
                        return GameRecord(
                            index=puzzle_index,
                            color=tracker.color,
                            outcome="win",
                            plies=len(tracker.moves),
                            moves=list(tracker.moves),
                            duration_sec=time.monotonic() - t0,
                            note=f"fen={tracker.start_fen}",
                        )
                continue

            if res.status == "OK":
                wait_streak = 0
                ambiguous_streak = 0
                retry_streak = 0
                ply_no = (len(tracker.moves) + 1) // 2
                cache_tag = " [ponder-hit]" if res.from_ponder_cache else ""
                self.log(
                    f"Puzzle #{puzzle_index} M{ply_no}: opp={res.opp_move} -> {res.best_move} "
                    f"({res.gesture}, {res.score}){cache_tag}"
                )
                self.execute_move(res, f"puzzle move {ply_no}", geometry=tracker.geometry)
                if self.ponder and res.ponder_move:
                    self.engine.start_ponder(
                        tracker.moves,
                        res.ponder_move,
                        movetime_ms=max(300, puzzle_movetime),
                        start_fen=tracker.start_fen,
                    )
                continue

            if res.status == "RETRY_LAST":
                wait_streak = 0
                ambiguous_streak = 0
                retry_streak += 1
                # If Move 1 repeatedly fails to register and orientation wasn't pinned,
                # the recognizer likely inverted W/B on a clustered endgame — flip and re-solve once!
                if (
                    retry_streak == 2
                    and len(tracker.moves) == 1
                    and not flipped_orientation
                    and not self.puzzle_color
                    and not self.puzzle_fen
                ):
                    alt_color = "w" if tracker.color == "b" else "b"
                    self.log(
                        f"Puzzle #{puzzle_index}: move 1 ({res.best_move}) rejected twice as {tracker.color.upper()} "
                        f"— flipping orientation to {alt_color.upper()} and re-solving..."
                    )
                    flipped_orientation = True
                    retry_streak = 0
                    alt_tracker = GameTracker(
                        self.engine, geometry=tracker.geometry, move_mode=self.move_mode
                    )
                    alt_res = alt_tracker.sync_puzzle(
                        im,
                        movetime_ms=puzzle_movetime,
                        color_override=alt_color,
                        screen_w=self.screen_w,
                        screen_h=self.screen_h,
                        y0_override=self.board_y0,
                    )
                    if alt_res.status == "OK":
                        tracker = alt_tracker
                        self.log(
                            f"Puzzle #{puzzle_index} re-synced as {alt_res.color.upper()} | "
                            f"play {alt_res.best_move} ({alt_res.gesture}, {alt_res.score or 'eval'}) | {alt_res.details}"
                        )
                        self.execute_move(alt_res, "puzzle move 1 (flipped)", geometry=tracker.geometry)
                        if self.ponder and alt_res.ponder_move:
                            self.engine.start_ponder(
                                tracker.moves,
                                alt_res.ponder_move,
                                movetime_ms=max(300, puzzle_movetime),
                                start_fen=tracker.start_fen,
                            )
                        continue
                if retry_streak > 3:
                    self.engine.stop_ponder()
                    self._maybe_save_debug(f"p{puzzle_index}_retry_limit", tr)
                    self.log(
                        f"Puzzle #{puzzle_index}: move {res.best_move} still did not register after 3 retries; stopping cleanly."
                    )
                    return GameRecord(
                        index=puzzle_index,
                        color=tracker.color,
                        outcome="aborted",
                        plies=len(tracker.moves),
                        moves=list(tracker.moves),
                        duration_sec=time.monotonic() - t0,
                        note=f"retry_limit_exceeded move={res.best_move} fen={tracker.start_fen}",
                    )
                self.log(
                    f"Puzzle #{puzzle_index}: previous move {res.best_move} did not register — retrying via double-tap ({retry_streak}/3)"
                )
                self.execute_move(res, "puzzle retry", geometry=tracker.geometry)
                continue

            if res.status == "GAME_OVER":
                self.engine.stop_ponder()
                self.log(f"Puzzle #{puzzle_index}: Stockfish reports no legal moves; awaiting solved overlay...")
                time.sleep(1.2)
                continue

            ambiguous_streak += 1
            self._maybe_save_debug(f"p{puzzle_index}_step_amb_{ambiguous_streak}", tr)
            self.log(f"Puzzle #{puzzle_index} AMBIGUOUS ({ambiguous_streak}/4): {res.details}")
            if ambiguous_streak >= 4:
                self.engine.stop_ponder()
                return GameRecord(
                    index=puzzle_index,
                    color=tracker.color,
                    outcome="ambiguous",
                    plies=len(tracker.moves),
                    moves=list(tracker.moves),
                    duration_sec=time.monotonic() - t0,
                    note=res.details,
                )

        self.engine.stop_ponder()
        return GameRecord(
            index=puzzle_index,
            color=tracker.color,
            outcome="cancelled",
            plies=len(tracker.moves),
            moves=list(tracker.moves),
            duration_sec=time.monotonic() - t0,
        )

    def run_session(self, target_games: int = 1, target_wins: Optional[int] = None) -> List[GameRecord]:
        if self.mode == "puzzle":
            max_puzzles = max(1, target_games)
            for idx in range(1, max_puzzles + 1):
                if self.stop_requested:
                    break
                rec = self.play_daily_puzzle(puzzle_index=idx)
                self.records.append(rec)
                if self.save_dir and rec.moves:
                    self.save_dir.mkdir(parents=True, exist_ok=True)
                    (self.save_dir / f"puzzle_{idx}_{rec.outcome}.json").write_text(
                        json.dumps(rec.__dict__, indent=2), encoding="utf-8"
                    )
                if rec.outcome != "win" or self.dry_run:
                    break
                # If more puzzles requested, check whether we landed on a chained next puzzle (e.g. lesson)
                if idx < max_puzzles and not self.stop_requested:
                    tr = self.pinky.observe(wait_ms=600)
                    next_state = detect_ui_state(tr.parsed_screen())
                    if next_state not in ("PUZZLE_ACTIVE", "MATCH_ACTIVE"):
                        self.log(f"Puzzle session complete after {idx} puzzle(s) (screen={next_state}).")
                        break
            return self.records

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
        choices=("random", "oscar", "current", "puzzle"),
        default="random",
        help="random=随机对手, oscar=挑战奥斯卡, current=接管当前棋局, puzzle=每日谜题",
    )
    p.add_argument("--fen", type=str, default=None, help="Optional verified starting FEN for --mode puzzle")
    p.add_argument(
        "--color",
        choices=("w", "b"),
        default=None,
        help="Optional player side override (w/b) for --mode puzzle",
    )
    p.add_argument(
        "--init-moves",
        type=str,
        default=None,
        help="Optional space-separated UCI moves to resume a mid-game match in --mode current",
    )
    p.add_argument(
        "--replay-puzzle",
        action="store_true",
        help="In --mode puzzle, tap '重来'/'Replay' if today's puzzle is already solved",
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
                puzzle_fen=args.fen,
                puzzle_color=args.color,
                replay_puzzle=args.replay_puzzle,
                init_moves=args.init_moves.split() if args.init_moves else None,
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
