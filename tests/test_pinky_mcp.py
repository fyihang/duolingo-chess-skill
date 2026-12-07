"""Unit tests for scripts/pinky_mcp.py using an in-process mock stdio JSON-RPC server."""

from __future__ import annotations

import base64
import io
import json
import sys
import unittest
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from pinky_mcp import PinkyMCPClient, parse_screen  # noqa: E402

MOCK_SERVER_CODE = r"""
import base64, io, json, sys
from PIL import Image

approval_seen = False

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    mid = msg.get("id")
    if mid is None:
        continue
    if method == "initialize":
        resp = {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2024-11-05", "capabilities": {}}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
    elif method == "tools/list":
        # Emit a notification before responding to verify notification skipping
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}) + "\n")
        resp = {"jsonrpc": "2.0", "id": mid, "result": {"tools": [{"name": "phone_connect"}, {"name": "phone_observe"}]}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
    elif method == "tools/call":
        name = msg["params"]["name"]
        args = msg["params"]["arguments"]
        if name == "phone_connect":
            if "approval_id" not in args:
                resp = {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "approval_pending approval_id: apr-42"}], "isError": False}}
            else:
                text = "settled · MockPhone\ndevice: MOCK-123\nscreen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n[14] button \"开始对局、+\u200e30\u200e 经验\" @585,1900\n"
                resp = {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": False}}
        elif name == "phone_observe":
            im = Image.new("RGB", (64, 64), (10, 20, 30))
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            resp = {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "content": [
                        {"type": "text", "text": "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n[26] button \"退出\" @108,252\nocr \"9:55\" @413,252"},
                        {"type": "image", "mimeType": "image/png", "data": b64},
                    ],
                    "isError": False,
                },
            }
        else:
            resp = {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": f"ok:{name}:{args.get('device','')}"}], "isError": False}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()
"""


class TestPinkyMCPClient(unittest.TestCase):
    def test_handshake_approval_retry_and_image_decode(self) -> None:
        cmd = [sys.executable, "-c", MOCK_SERVER_CODE]
        with PinkyMCPClient(command=cmd) as client:
            tools = client.list_tools()
            self.assertIn("phone_connect", tools)

            conn = client.connect(task="Test chess", apps=["Duolingo"])
            self.assertFalse(conn.is_error)
            self.assertEqual(client.device_id, "MOCK-123")
            screen = conn.parsed_screen()
            self.assertEqual((screen.screen_w, screen.screen_h), (1170, 2532))
            self.assertEqual(screen.bundle_id, "com.duolingo.DuolingoMobile")
            btn = screen.find_element(("开始对局",), role="button")
            self.assertIsNotNone(btn)
            self.assertEqual(btn.ref, 14)

            obs = client.observe(screenshot=True, wait_ms=500)
            im = obs.first_image()
            self.assertIsNotNone(im)
            self.assertEqual(im.size, (64, 64))
            obs_screen = obs.parsed_screen()
            self.assertEqual(obs_screen.ocr[0].clean_text, "9:55")

            rel = client.release(outcome="done", summary="ok")
            self.assertIsNotNone(rel)
            self.assertIn("MOCK-123", rel.text)

    def test_parse_screen_bidi_and_states(self) -> None:
        raw = (
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[13] button "挑战随机对手" @585,1664 selected\n'
            '[29] button "悔棋" @1050,2306 disabled\n'
            '+ [233] text "还剩 \u200e58:06\u200e" @636,1868\n'
        )
        screen = parse_screen(raw)
        sel = screen.find_element(("挑战随机对手",), role="button")
        self.assertIsNotNone(sel)
        self.assertTrue(sel.selected)
        self.assertIsNone(screen.find_element(("悔棋",), role="button", allow_disabled=False))
        self.assertIsNotNone(screen.find_element(("悔棋",), role="button", allow_disabled=True))
        self.assertTrue(screen.contains_any(("58:06",)))

        # Elements without @x,y coordinates (e.g. iOS accessibility tree on active chess board)
        no_coords = parse_screen(
            "screen 1170x2532 · app: Duolingo (com.duolingo.DuolingoMobile) · portrait · keyboard hidden\n"
            '[27] button "退出"\n'
            'ocr "8:23" @409,252\n'
        )
        exit_btn = no_coords.find_element(("退出",), role="button")
        self.assertIsNotNone(exit_btn)
        self.assertEqual(exit_btn.ref, 27)
        self.assertFalse(exit_btn.has_coords)


if __name__ == "__main__":
    unittest.main()
