#!/usr/bin/env python3
"""Zero-dependency stdio JSON-RPC 2.0 MCP client for Pinky.app.

Communicates directly with `/Applications/Pinky.app/Contents/MacOS/Pinky mcp`
(newline-delimited JSON-RPC 2.0 over stdio), parses Pinky's UI accessibility
tree + OCR output, decodes inline screenshots, and handles `approval_pending`
prompts gracefully.
"""

from __future__ import annotations

import base64
import io
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image

DEFAULT_PINKY_BIN = "/Applications/Pinky.app/Contents/MacOS/Pinky"
BIDI_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")
SCREEN_HDR_RE = re.compile(
    r"screen\s+(\d+)x(\d+)\s+·\s+app:\s+([^\(·]+?)(?:\s+\(([^)]+)\))?\s+·"
)
ELEMENT_RE = re.compile(
    r"^\s*(?:[+~-]\s+)?\[(\d+)\]\s+(\w+)(?:\s+\"(.*?)\")?(?:\s+@(\d+),(\d+))?(?:\s+(.*))?$"
)
OCR_RE = re.compile(r"^\s*(?:[+~-]\s+)?ocr\s+\"(.*?)\"\s+@(\d+),(\d+)\s*$")
TOAST_RE = re.compile(r"^\s*toast:\s+\"(.*?)\"\s*$")
APPROVAL_ID_RE = re.compile(r"approval_id[\s:=]+[\"']?([A-Za-z0-9_.:-]+)[\"']?")
DEVICE_ID_RE = re.compile(r"^device:\s*(\S+)\s*$", re.MULTILINE)


def strip_bidi(text: str) -> str:
    return BIDI_RE.sub("", text).strip()


@dataclass(frozen=True)
class UIElement:
    ref: int
    role: str
    label: str
    x: int
    y: int
    state: str = ""
    has_coords: bool = True

    @property
    def clean_label(self) -> str:
        return strip_bidi(self.label)

    @property
    def disabled(self) -> bool:
        return "disabled" in self.state.lower()

    @property
    def selected(self) -> bool:
        return "selected" in self.state.lower()


@dataclass(frozen=True)
class OCRItem:
    text: str
    x: int
    y: int

    @property
    def clean_text(self) -> str:
        return strip_bidi(self.text)


@dataclass
class ParsedScreen:
    raw_text: str
    screen_w: Optional[int] = None
    screen_h: Optional[int] = None
    app_name: str = ""
    bundle_id: str = ""
    elements: List[UIElement] = field(default_factory=list)
    ocr: List[OCRItem] = field(default_factory=list)
    toasts: List[str] = field(default_factory=list)

    def all_texts(self) -> List[str]:
        out = [e.clean_label for e in self.elements if e.clean_label]
        out.extend(o.clean_text for o in self.ocr if o.clean_text)
        out.extend(strip_bidi(t) for t in self.toasts if strip_bidi(t))
        return out

    def contains_any(self, needles: Tuple[str, ...]) -> bool:
        texts = self.all_texts()
        if not texts:
            return False
        hay_lower = "\n".join(texts).lower()
        return any(n.lower() in hay_lower for n in needles)

    def find_element(
        self,
        patterns: Tuple[str, ...],
        role: Optional[str] = None,
        allow_disabled: bool = False,
    ) -> Optional[UIElement]:
        for pat in patterns:
            pl = pat.lower()
            for el in self.elements:
                if role and el.role != role:
                    continue
                if not allow_disabled and el.disabled:
                    continue
                if pl in el.clean_label.lower():
                    return el
        return None


def parse_screen(text: str) -> ParsedScreen:
    screen = ParsedScreen(raw_text=text)
    m_hdr = SCREEN_HDR_RE.search(text)
    if m_hdr:
        screen.screen_w = int(m_hdr.group(1))
        screen.screen_h = int(m_hdr.group(2))
        screen.app_name = m_hdr.group(3).strip()
        screen.bundle_id = (m_hdr.group(4) or "").strip()

    for line in text.splitlines():
        m_el = ELEMENT_RE.match(line)
        if m_el:
            has_coords = m_el.group(4) is not None and m_el.group(5) is not None
            screen.elements.append(
                UIElement(
                    ref=int(m_el.group(1)),
                    role=m_el.group(2),
                    label=m_el.group(3) or "",
                    x=int(m_el.group(4)) if has_coords else 0,
                    y=int(m_el.group(5)) if has_coords else 0,
                    state=(m_el.group(6) or "").strip(),
                    has_coords=has_coords,
                )
            )
            continue
        m_ocr = OCR_RE.match(line)
        if m_ocr:
            screen.ocr.append(
                OCRItem(
                    text=m_ocr.group(1),
                    x=int(m_ocr.group(2)),
                    y=int(m_ocr.group(3)),
                )
            )
            continue
        m_toast = TOAST_RE.match(line)
        if m_toast:
            screen.toasts.append(m_toast.group(1))
    return screen


@dataclass
class ToolResult:
    text: str
    images: List[Tuple[str, bytes]]
    is_error: bool
    raw: Dict[str, Any]

    def first_image(self) -> Optional[Image.Image]:
        if not self.images:
            return None
        _, data = self.images[0]
        return Image.open(io.BytesIO(data)).convert("RGB")

    def parsed_screen(self) -> ParsedScreen:
        return parse_screen(self.text)

    @property
    def approval_id(self) -> Optional[str]:
        if "approval_pending" not in self.text:
            return None
        m = APPROVAL_ID_RE.search(self.text)
        return m.group(1) if m else None


class PinkyMCPError(RuntimeError):
    """Raised on JSON-RPC protocol errors or fatal Pinky transport failures."""


def find_pinky_binary(explicit_path: Optional[str] = None) -> List[str]:
    candidate = explicit_path or os.environ.get("PINKY_BIN") or DEFAULT_PINKY_BIN
    if Path(candidate).is_file():
        return [candidate, "mcp"]
    raise FileNotFoundError(
        f"Pinky binary not found at {candidate}. Install Pinky.app or pass --pinky-bin."
    )


class PinkyMCPClient:
    """Thread-safe stdio JSON-RPC 2.0 client for Pinky MCP."""

    def __init__(
        self,
        command: Optional[List[str]] = None,
        client_name: str = "duolingo-chess-autoplay",
        client_version: str = "1.0.0",
        verbose: bool = False,
    ) -> None:
        self.command = command or find_pinky_binary()
        self.client_name = client_name
        self.client_version = client_version
        self.verbose = verbose

        self._proc: Optional[subprocess.Popen[str]] = None
        self._req_id = 0
        self._write_lock = threading.Lock()
        self._pending: Dict[int, "queue.Queue[Dict[str, Any]]"] = {}
        self._pending_lock = threading.Lock()
        self._reader_thread: Optional[threading.Thread] = None
        self._closed = False
        self.device_id: Optional[str] = None

    def start(self, timeout: float = 15.0) -> Dict[str, Any]:
        self._proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._reader_thread = threading.Thread(
            target=self._read_loop, name="pinky-mcp-reader", daemon=True
        )
        self._reader_thread.start()

        resp = self._rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": self.client_name, "version": self.client_version},
            },
            timeout=timeout,
        )
        self._notify("notifications/initialized")
        return resp

    def _read_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            for raw in self._proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    if self.verbose:
                        print(f"[pinky-mcp] non-json stdout: {line[:160]}", file=sys.stderr)
                    continue
                msg_id = msg.get("id")
                if msg_id is not None:
                    with self._pending_lock:
                        q = self._pending.pop(int(msg_id), None)
                    if q is not None:
                        q.put(msg)
                elif self.verbose:
                    print(f"[pinky-mcp] notification: {msg.get('method')}", file=sys.stderr)
        finally:
            # Wake up any waiters on EOF
            with self._pending_lock:
                for q in self._pending.values():
                    q.put({"error": {"code": -32000, "message": "Pinky MCP stream closed"}})
                self._pending.clear()

    def _notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        payload: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._send_raw(payload)

    def _send_raw(self, payload: Dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None or self._proc.poll() is not None:
            raise PinkyMCPError("Pinky MCP process is not running")
        line = json.dumps(payload, separators=(",", ":")) + "\n"
        with self._write_lock:
            self._proc.stdin.write(line)
            self._proc.stdin.flush()

    def _rpc(self, method: str, params: Dict[str, Any], timeout: float = 90.0) -> Dict[str, Any]:
        with self._pending_lock:
            self._req_id += 1
            rid = self._req_id
            q: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=1)
            self._pending[rid] = q

        self._send_raw({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        try:
            msg = q.get(timeout=timeout)
        except queue.Empty as exc:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise PinkyMCPError(f"Timed out waiting for MCP response to {method}") from exc

        if "error" in msg:
            raise PinkyMCPError(f"MCP error in {method}: {msg['error']}")
        return msg.get("result", {})

    def list_tools(self, timeout: float = 15.0) -> List[str]:
        res = self._rpc("tools/list", {}, timeout=timeout)
        return [t["name"] for t in res.get("tools", [])]

    def call_tool(
        self,
        name: str,
        arguments: Optional[Dict[str, Any]] = None,
        timeout: float = 90.0,
        wait_approval: bool = True,
        max_approval_retries: int = 12,
    ) -> ToolResult:
        args = dict(arguments or {})
        if self.device_id and "device" not in args and name != "phone_connect":
            args["device"] = self.device_id

        attempts = 0
        while True:
            result = self._rpc("tools/call", {"name": name, "arguments": args}, timeout=timeout)
            text_parts: List[str] = []
            images: List[Tuple[str, bytes]] = []
            for item in result.get("content", []):
                ctype = item.get("type")
                if ctype == "text":
                    text_parts.append(item.get("text", ""))
                elif ctype == "image":
                    mime = item.get("mimeType", "image/jpeg")
                    raw_b64 = item.get("data", "")
                    if raw_b64:
                        images.append((mime, base64.b64decode(raw_b64)))

            tr = ToolResult(
                text="\n".join(text_parts),
                images=images,
                is_error=bool(result.get("isError", False)),
                raw=result,
            )

            aid = tr.approval_id
            if aid and wait_approval and attempts < max_approval_retries:
                attempts += 1
                print(
                    f"[pinky] Waiting for approval in Pinky app ({name}, attempt {attempts})...",
                    file=sys.stderr,
                    flush=True,
                )
                args["approval_id"] = aid
                continue

            if name == "phone_connect" and not tr.is_error:
                m_dev = DEVICE_ID_RE.search(tr.text)
                if m_dev and not self.device_id:
                    self.device_id = m_dev.group(1)

            return tr

    def connect(
        self,
        task: str,
        device: Optional[str] = None,
        apps: Optional[List[str]] = None,
    ) -> ToolResult:
        args: Dict[str, Any] = {"task": task}
        if device:
            args["device"] = device
            self.device_id = device
        if apps:
            args["apps"] = apps
        return self.call_tool("phone_connect", args, timeout=120.0)

    def observe(
        self,
        screenshot: bool = False,
        wait_ms: int = 0,
        ocr: bool = False,
        save: Optional[str] = None,
    ) -> ToolResult:
        args: Dict[str, Any] = {}
        if screenshot:
            args["screenshot"] = True
        if wait_ms > 0:
            args["wait_ms"] = min(30000, int(wait_ms))
        if ocr:
            args["ocr"] = True
        if save:
            args["save"] = save
        return self.call_tool("phone_observe", args, timeout=60.0)

    def tap(
        self,
        *,
        ref: Optional[int] = None,
        x: Optional[int] = None,
        y: Optional[int] = None,
        settle_ms: Optional[int] = None,
        intent: Optional[str] = None,
    ) -> ToolResult:
        args: Dict[str, Any] = {}
        if ref is not None:
            args["ref"] = int(ref)
        else:
            assert x is not None and y is not None
            args["x"] = int(x)
            args["y"] = int(y)
        if settle_ms is not None:
            args["settle_ms"] = int(settle_ms)
        if intent:
            args["intent"] = intent
        return self.call_tool("phone_tap", args)

    def drag(
        self,
        from_xy: Tuple[int, int],
        to_xy: Tuple[int, int],
        duration_ms: int = 150,
        hold_ms: int = 0,
        pause_ms: int = 50,
        settle_ms: int = 150,
        intent: Optional[str] = None,
    ) -> ToolResult:
        args: Dict[str, Any] = {
            "from": {"x": int(from_xy[0]), "y": int(from_xy[1])},
            "to": {"x": int(to_xy[0]), "y": int(to_xy[1])},
            "duration_ms": int(duration_ms),
            "hold_ms": int(hold_ms),
            "pause_ms": int(pause_ms),
            "settle_ms": int(settle_ms),
        }
        if intent:
            args["intent"] = intent
        return self.call_tool("phone_drag", args)

    def batch(self, steps: List[Dict[str, Any]], intent: Optional[str] = None) -> ToolResult:
        args: Dict[str, Any] = {"steps": steps}
        if intent:
            args["intent"] = intent
        return self.call_tool("phone_batch", args, timeout=75.0)

    def launch(self, app: str, intent: Optional[str] = None) -> ToolResult:
        args: Dict[str, Any] = {"app": app}
        if intent:
            args["intent"] = intent
        return self.call_tool("phone_launch", args)

    def wait_for(
        self,
        *,
        text: Optional[str] = None,
        any_texts: Optional[List[str]] = None,
        timeout_ms: int = 25000,
    ) -> ToolResult:
        args: Dict[str, Any] = {"timeout_ms": min(45000, int(timeout_ms))}
        if text:
            args["text"] = text
        if any_texts:
            args["any"] = any_texts
        return self.call_tool("phone_wait_for", args, timeout=max(30.0, timeout_ms / 1000.0 + 15.0))

    def release(self, outcome: str = "done", summary: str = "") -> Optional[ToolResult]:
        if self._proc is None or self._proc.poll() is not None:
            return None
        args: Dict[str, Any] = {"outcome": outcome}
        if summary:
            args["summary"] = summary
        try:
            return self.call_tool("phone_release", args, timeout=15.0, wait_approval=False)
        except Exception:
            return None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._proc is not None:
            proc = self._proc
            self._proc = None
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            finally:
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass

    def __enter__(self) -> "PinkyMCPClient":
        self.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
