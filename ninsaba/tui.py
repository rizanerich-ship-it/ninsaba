"""Interaktív felület (TUI) — prompt_toolkit + Tokyo Night színek, streamelt kimenet."""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import __version__
from . import api, automemory
from . import config as cfgmod
from . import i18n, session as sessmod
from .agent import Agent
from .themes import Styler, get_theme, scale_hex
from .wizard import WizardAborted, run_wizard

SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
TOOL_OUTPUT_LINES = 10
# A beviteli mezőben a ← (üres mezőnél) ezt a jelölőt adja vissza → munkamenet-központ.
SESSIONS_KEY = "\x00ninsaba-sessions\x00"

# A Nisaba-jel: a sumér NAGA ékjel (𒉀, U+12240) a Noto Sans Cuneiform betűtípus valódi
# glyphjéből pontozva (braille, 2×4 pont/cella) — 44 oszlop × 17 sor.
# Az üres cella U+2800 BRAILLE PATTERN BLANK (nem szóköz: arányos betűnél a szóköz
# elcsúsztatja a sorokat). A banner FÖLÉ kerül, arany színnel.
NAGA_LOGO = (
    "⠀⠀⠀⠀⠀⠀⣠⣾⠃⠀⠀⠀⢀⣄⠀⠀⠀⠀⠀⠀⢀⣄⠀⠀⠀⠀⠀⢠⣄⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀",
    "⠀⠀⠀⠀⣠⣾⡿⠁⠀⠀⢀⣴⣿⣿⣧⡀⠀⠀⢀⣴⣿⣿⣷⡀⠀⠀⢀⣾⣿⣷⣦⡀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀",
    "⠀⢀⣠⣾⣿⡟⠁⠀⠀⣠⡿⠟⢋⣍⠛⠿⣦⣠⡾⠟⢋⣍⠛⠿⣦⡀⠛⠻⠿⣿⣿⣿⣷⣄⡀⠀⠀⠀⠀⠀⠀⠀⠀⠀",
    "⠴⣿⣿⣿⣏⠀⠀⠀⠀⠁⢀⣴⣿⣿⣧⡀⠈⠁⠀⣴⣿⣿⣷⡀⠈⠁⠀⠀⠀⠀⠈⠙⠻⠿⣿⣶⣄⡀⠀⠀⠀⠀⠀⠀",
    "⠀⠈⠻⣿⣿⣆⠀⠀⠀⣠⡾⠟⢋⣍⠻⢿⣦⣠⡾⠟⢋⣍⠛⢿⣦⡀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠉⠛⠿⢷⣤⡀⠀⠀⠀",
    "⠀⠀⠀⠀⠙⢿⣧⣠⡀⠁⠀⣴⣿⣿⣦⡀⠈⠉⠀⣰⣿⣿⣧⡀⠈⠁⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠈⠙⠳⢦⣄",
    "⠀⠀⠀⠀⠀⣠⣽⠿⠄⣠⡾⠟⢋⣝⠻⢿⣦⣠⡾⠟⢋⣍⠻⢿⣦⡀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢀⣠⡴⠞⠋⠀",
    "⠀⠀⠀⣠⣾⣿⠏⠀⠀⠉⠀⣰⣿⣿⣦⡀⠈⠉⠀⣠⣿⣿⣧⡀⠈⠁⠀⠀⠀⠀⠀⠀⠀⠀⣀⣤⣶⡾⠟⠉⠀⠀⠀⠀",
    "⢀⣤⣾⣿⣿⠃⠀⠀⠀⣠⣾⠟⢋⣝⠻⢿⣆⣠⣾⠿⢋⣍⠻⢿⣦⠀⠀⠀⠀⣀⣠⣴⣾⣿⡿⠛⠁⠀⠀⠀⠀⠀⠀⠀",
    "⠙⠻⣿⣿⣧⡀⠀⠀⠈⠉⠀⣠⣿⣿⣦⡀⠈⠉⠀⣠⣿⣿⣦⡀⠈⠁⢴⣶⣿⣿⣿⡿⠟⠁⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀",
    "⠀⠀⠈⠛⢿⣷⡄⠀⠀⣠⣾⠟⠋⠙⠻⢿⣆⣠⣾⠿⠋⠙⠻⢿⣦⠀⠀⢻⣿⠟⠋⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀",
    "⠀⠀⠀⠀⠀⠙⢿⣦⠀⠉⠀⠀⠀⢀⠀⠀⠈⠉⠀⠀⣀⠀⠀⠀⠈⠁⠀⠈⠁⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀",
    "⠀⠀⠀⠀⠀⠀⠀⠈⠁⠀⠀⠀⠀⠘⣿⣿⣿⣿⣿⣿⠏⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀",
    "⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢹⣿⣿⣿⣿⡟⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀",
    "⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢻⣿⣿⣿⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀",
    "⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠘⣿⣿⠇⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀",
    "⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢻⡿⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀",
)
# A logó árnyalata cellánként (0–9): a jel széle felé halványabb (4 ≈ 45% arany,
# 9 = teljes arany). 0 = üres cella — nincs színezve. Ugyanolyan alakú, mint a NAGA_LOGO.
NAGA_LOGO_SHADE = (
    "00000055400045000000450000045000000000000000",
    "00005654004677640046786400469764000000000000",
    "04578640045654555455545554566787754000000000",
    "46995000044677644405786444000045666654000000",
    "04677500045554655555545554000000000455554000",
    "00005655440577644405776444000000000000044444",
    "00000555455555655555546554000000000000454440",
    "00057750040577644405676444000000004555540000",
    "45796400055555654556546540000456766540000000",
    "56886400440567644405676444567997640000000000",
    "00456640055555654556556540057650000000000000",
    "00000554040004004400400044044000000000000000",
    "00000004400004577776500000000000000000000000",
    "00000000000000489995000000000000000000000000",
    "00000000000000059950000000000000000000000000",
    "00000000000000046740000000000000000000000000",
    "00000000000000005500000000000000000000000000",
)
# A logó csak akkor kerül ki, ha a terminál elég széles (a 2 oszlop behúzással együtt).
NAGA_LOGO_MIN_COLS = max(len(ln) for ln in NAGA_LOGO) + 2


def _terminal_columns() -> int:
    """A terminál szélessége oszlopban (ha nem olvasható: 80)."""
    try:
        return shutil.get_terminal_size().columns
    except Exception:  # noqa: BLE001
        return 80


def _logo_line(st: Styler, line: str, shade: str) -> str:
    """A logó egy sora: az azonos árnyalatú cellák egy színt kapnak (0 = üres cella)."""
    yellow = st.theme.hex("yellow")
    out: list[str] = []
    start = 0
    while start < len(line):
        end = start + 1
        while end < len(line) and shade[end] == shade[start]:
            end += 1
        level = int(shade[start])
        chunk = line[start:end]
        out.append(chunk if level == 0 else st.paint(chunk, scale_hex(yellow, level / 9)))
        start = end
    return "".join(out)


def _choose_from_models(current: str, models: list[str]) -> str | None:
    """Nyílválasztó (prompt_toolkit.choice) a modell-listából.

    None = megszakítva (Ctrl+C) vagy nincs prompt_toolkit/terminál."""
    try:
        from prompt_toolkit.shortcuts import choice
    except Exception:  # noqa: BLE001
        return None
    options = [(m, f"{m}  ←" if m == current else m) for m in models]
    try:
        return choice(
            i18n.t("tui.model_pick"),
            options=options,
            default=current if current in models else None,
            bottom_toolbar=i18n.t("tui.model_pick_hint"),
        )
    except KeyboardInterrupt:
        return None
    except Exception:  # noqa: BLE001 — nincs TTY: marad a sima kiírás
        return None


class Console:
    """Kimenet (a tesztekben elkapható stream-mel)."""

    def __init__(self, out=None):
        self.out = out or sys.stdout

    @property
    def tty(self) -> bool:
        try:
            return bool(self.out.isatty())
        except Exception:  # noqa: BLE001
            return False

    def write(self, text: str) -> None:
        self.out.write(text)
        try:
            self.out.flush()
        except Exception:  # noqa: BLE001
            pass

    def line(self, text: str = "") -> None:
        self.write(text + "\n")


class Spinner:
    """Gondolkodik-jelző (csak terminálon; felülírja a saját sorát)."""

    def __init__(self, console: Console, interval: float = 0.1):
        self.console = console
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, text: str) -> None:
        if not self.console.tty or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        started = time.monotonic()

        def loop() -> None:
            i = 0
            while not self._stop.is_set():
                elapsed = int(time.monotonic() - started)
                frame = SPINNER_FRAMES[i % len(SPINNER_FRAMES)]
                self.console.write(f"\r{frame} {text}… {elapsed}s ")
                i += 1
                self._stop.wait(self.interval)

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if not self._thread:
            return
        self._stop.set()
        self._thread.join(timeout=0.5)
        self._thread = None
        if self.console.tty:
            self.console.write("\r" + " " * 40 + "\r")


def copy_to_clipboard(text: str, console: Console) -> bool:
    """Vágólap: wl-copy / xclip / xsel / pbcopy / clip.exe, végül OSC 52 (terminálon)."""
    data = text.encode("utf-8")
    commands = [
        ["wl-copy"],
        ["xclip", "-selection", "clipboard"],
        ["xsel", "--clipboard", "--input"],
        ["pbcopy"],
        ["clip.exe"],
    ]
    for cmd in commands:
        try:
            r = subprocess.run(cmd, input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
            if r.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    if console.tty:
        try:
            payload = base64.b64encode(data).decode("ascii")
            console.write(f"\x1b]52;c;{payload}\x07")
            return True
        except Exception:  # noqa: BLE001
            return False
    return False


def notice_token(text: str) -> str:
    """A notice színe: hiba-szó (angol vagy magyar) → piros, különben halvány."""
    low = text.lower()
    return "red" if ("error" in low or "hiba" in low) else "dim"


class TUI:
    def __init__(
        self,
        agent: Agent,
        cfg: dict[str, Any],
        *,
        api_key: str = "",
        console: Console | None = None,
        read_input: Callable[[], str] | None = None,
        ask_fn: Callable[[str], str] | None = None,
        extract_stream_fn: Callable[..., api.ChatResult] | None = None,
    ):
        self.agent = agent
        self.cfg = cfg
        self.api_key = api_key
        self.console = console or Console()
        self._read_input = read_input
        self._ask_fn = ask_fn  # None = input() / prompt_toolkit
        self._extract_stream_fn = extract_stream_fn
        self.spinner = Spinner(self.console)
        self.styler = Styler(
            get_theme(str(cfg.get("theme") or "tokyo-night")),
            enabled=self.console.tty and not os.environ.get("NO_COLOR"),
        )
        self._stream_started = False
        self._stream_newline = True
        self._last_ctrl_c = 0.0
        self._session = None
        self._last_answer = ""
        self._attach_hooks()

    # --- események ----------------------------------------------------------

    def _attach_hooks(self) -> None:
        h = self.agent.hooks
        h.on_text = self._on_text
        h.on_state = self._on_state
        h.on_retry = self._on_retry
        h.on_notice = self._on_notice
        h.on_tool_call = self._on_tool_call
        h.on_tool_result = self._on_tool_result
        h.approve = self._approve

    def _finish_stream_line(self) -> None:
        if self._stream_started and not self._stream_newline:
            self.console.line()
        self._stream_started = False
        self._stream_newline = True

    def _on_text(self, chunk: str) -> None:
        self.spinner.stop()
        self.console.write(self.styler.paint(chunk, "fg"))
        self._stream_started = True
        self._stream_newline = chunk.endswith("\n")

    def _on_state(self, state: str) -> None:
        if state == "thinking":
            self.spinner.start(self.styler.paint(i18n.t("tui.thinking"), "dim"))
        else:
            self.spinner.stop()

    def _on_retry(self, attempt: int, max_attempts: int, wait: float, partial: bool = False) -> None:
        self.spinner.stop()
        self._finish_stream_line()
        key = "tui.retry_partial" if partial else "tui.retry"
        self.console.line(self.styler.paint(i18n.t(key, attempt=attempt, max=max_attempts, wait=wait), "yellow"))

    def _on_notice(self, text: str) -> None:
        self.spinner.stop()
        self._finish_stream_line()
        token = notice_token(text)
        self.console.line(self.styler.paint(text, token))

    def _brief_args(self, args: dict[str, Any], limit: int = 200) -> str:
        try:
            raw = json.dumps(args, ensure_ascii=False)
        except (TypeError, ValueError):
            raw = str(args)
        return raw if len(raw) <= limit else raw[:limit] + "…"

    def _on_tool_call(self, name: str, args: dict[str, Any]) -> None:
        self.spinner.stop()
        self._finish_stream_line()
        self.console.line(self.styler.paint(i18n.t("tui.tool", name=name, args=self._brief_args(args)), "purple", bold=True))

    def _on_tool_result(self, name: str, args: dict[str, Any], result: str) -> None:
        lines = [l for l in (result or "").splitlines() if l.strip()]
        shown = lines[:TOOL_OUTPUT_LINES]
        token = "red" if (result or "").lstrip().startswith("ERROR") else "green"
        for line in shown:
            if len(line) > 200:
                line = line[:200] + "…"
            self.console.line(self.styler.paint(i18n.t("tui.tool_result", text=line), token))
        if len(lines) > TOOL_OUTPUT_LINES:
            self.console.line(
                self.styler.paint(
                    i18n.t("tui.folded", n=len(lines) - TOOL_OUTPUT_LINES, bytes=len(result or "")), "dim"
                )
            )

    # --- engedély-kapu ------------------------------------------------------

    def _ask(self, prompt: str) -> str:
        if self._ask_fn is not None:
            return self._ask_fn(prompt)
        try:
            return input(prompt)
        except EOFError:
            return ""

    def _approve(self, name: str, args: dict[str, Any]) -> str:
        self.spinner.stop()
        self._finish_stream_line()
        self.console.line(self.styler.paint(i18n.t("tui.approve_title", name=name), "orange", bold=True))
        try:
            pretty = json.dumps(args, ensure_ascii=False, indent=2)
        except (TypeError, ValueError):
            pretty = str(args)
        if len(pretty) > 4000:
            pretty = pretty[:4000] + "…"
        self.console.line(pretty)
        while True:
            ans = self._ask(i18n.t("tui.approve_question")).strip().lower()
            if ans in ("", "n", "no", "nem"):
                return "n"
            if ans in ("y", "yes", "igen"):
                return "y"
            if ans in ("a", "session", "munkamenet"):
                return "a"
            if ans in ("m", "mindig", "always"):
                return "m"
            self.console.line(i18n.t("tui.approve_invalid"))

    # --- bemenet / sor alatti sáv ------------------------------------------

    def _gate_label(self) -> str:
        mode = cfgmod.resolve_permission_mode(self.cfg) or "ask"
        return i18n.t("tui.gate_full" if mode == "full" else "tui.gate_ask")

    def toolbar_text(self) -> str:
        """A prompt_toolkit sor alatti sávja: modell, kapu, kör, token, cache, költség."""
        ag = self.agent
        parts = [f" {self.cfg.get('model') or '?'}", i18n.t("tui.gate_set", gate=self._gate_label())]
        if ag.total_requests:
            parts.append(f"{ag.last_round}·{ag.total_requests}")
            parts.append(f"tok {ag.total_prompt}+{ag.total_completion}")
            if ag.total_prompt and ag.total_cached:
                parts.append(f"cache {round(100 * ag.total_cached / ag.total_prompt)}%")
            cost = api.estimate_cost(
                api.Usage(prompt_tokens=ag.total_prompt, completion_tokens=ag.total_completion, cached_tokens=ag.total_cached),
                self.cfg.get("prices"),
            )
            if cost is not None:
                parts.append(f"~${cost:.4f}")
        return " │ ".join(parts) + " "

    def _prompt_text(self) -> str:
        name = str(self.cfg.get("name") or "Ninsaba")
        return self.styler.prompt("❯ ", "yellow") + self.styler.paint(name, "blue", bold=True) + " "

    def _default_reader(self):
        if self._read_input is not None:
            return self._read_input
        # prompt_toolkit: többsoros (Enter = küldés, Alt+Enter / Ctrl+J = új sor)
        try:
            from prompt_toolkit import PromptSession
            from prompt_toolkit.formatted_text import ANSI
            from prompt_toolkit.history import FileHistory
            from prompt_toolkit.key_binding import KeyBindings

            hist_path = cfgmod.data_dir() / "history"
            hist_path.parent.mkdir(parents=True, exist_ok=True)
            kb = KeyBindings()

            @kb.add("enter")
            def _accept(event):  # noqa: ANN001
                event.current_buffer.validate_and_handle()

            @kb.add("escape", "enter")
            def _newline1(event):  # noqa: ANN001
                event.current_buffer.insert_text("\n")

            @kb.add("c-j")
            def _newline2(event):  # noqa: ANN001
                event.current_buffer.insert_text("\n")

            @kb.add("left")
            def _left(event):  # noqa: ANN001
                buf = event.current_buffer
                if not buf.text and buf.cursor_position == 0:
                    event.app.exit(result=SESSIONS_KEY)
                else:
                    buf.cursor_left()

            self._session = PromptSession(
                history=FileHistory(str(hist_path)),
                multiline=True,
                key_bindings=kb,
                bottom_toolbar=self.toolbar_text,
            )
            return lambda: self._session.prompt(ANSI(self._prompt_text()))
        except Exception:  # noqa: BLE001 — prompt_toolkit nélkül sima input
            return lambda: input(self._prompt_text())

    # --- fő hurok -----------------------------------------------------------

    def banner(self) -> None:
        """A fejléc a DeepSeek CLI elrendezésében (címkézett sorok, elválasztó, üdvözlés)."""
        name = str(self.cfg.get("name") or "Ninsaba")
        st = self.styler
        rule = "  " + st.paint("─" * 45, "dim")

        def row(label: str, value: str, token: str = "fg") -> str:
            return "  " + st.paint(f"{label:<9}", "cyan") + " " + st.paint(value, token)

        lines: list[str] = []
        # A Nisaba-jel (sumér NAGA) a fejléc fölé — csak terminálon és elég széles soron.
        if self.console.tty and _terminal_columns() >= NAGA_LOGO_MIN_COLS:
            lines += [
                "  " + _logo_line(st, ln, sh) for ln, sh in zip(NAGA_LOGO, NAGA_LOGO_SHADE)
            ]
            lines.append("")
        lines += [
            "  "
            + st.paint(f"{name.upper()}  v{__version__}", "yellow", bold=True)
            + "  "
            + st.paint("|  " + datetime.now().strftime("%Y-%m-%d %H:%M"), "dim"),
            rule,
            row(i18n.t("tui.banner_model"), str(self.cfg.get("model") or "?")),
            row(i18n.t("tui.banner_cwd"), str(self.agent.cwd)),
            row(i18n.t("tui.banner_gate"), self._gate_label()),
            row(i18n.t("tui.banner_session"), self.agent.session_id, "dim"),
            rule,
            "  " + st.paint(i18n.t("tui.banner_greet", name=name), "green"),
            "  " + st.paint(i18n.t("tui.banner_commands"), "dim"),
        ]
        for ln in lines:
            self.console.line(ln)
        self.console.line("")  # a DeepSeek CLI-ben is van egy üres sor a parancssor és a prompt között

    def run(self) -> None:
        self.banner()
        reader = self._default_reader()
        while True:
            try:
                line = reader()
            except EOFError:
                break
            except KeyboardInterrupt:
                now = time.monotonic()
                if now - self._last_ctrl_c < 1.5:
                    break
                self._last_ctrl_c = now
                self.console.line(i18n.t("tui.ctrl_c_hint"))
                continue
            if not line or not line.strip():
                continue
            text = line.strip()
            if text == SESSIONS_KEY:
                self.open_sessions_center()
                continue
            if text in ("/exit", "/quit", "/q"):
                break
            if text.startswith("/"):
                self.command(text)
                continue
            self.run_user_text(line)
        self.finish()

    def run_user_text(self, text: str) -> str | None:
        """Egy felhasználói üzenet futtatása; az API-hibát itt nyeljük el, olvashatóan."""
        self._stream_started = False
        self._stream_newline = True
        result = None
        try:
            result = self.agent.run_turn(text)
        except KeyboardInterrupt:
            self.spinner.stop()
            self._finish_stream_line()
            self.console.line(self.styler.paint(i18n.t("tui.interrupted"), "yellow"))
        except api.APIError as e:
            self.spinner.stop()
            self._finish_stream_line()
            if e.is_auth:
                msg = i18n.t("tui.err_auth", err=str(e))
            elif e.is_payment:
                msg = i18n.t("tui.err_payment", err=str(e))
            else:
                msg = i18n.t("tui.err_api", err=str(e))
            self.console.line(self.styler.paint(msg, "red"))
        finally:
            self.spinner.stop()
            self._finish_stream_line()
        if result:
            self._last_answer = result
        return result

    # --- /parancsok ---------------------------------------------------------

    def _set_config(self, key: str, value: Any) -> None:
        cfgmod.save_config_value(key, value)
        self.cfg[key] = value

    def _rebuild_system(self) -> None:
        self.agent.messages[0] = {"role": "system", "content": self.agent.build_system_prompt()}

    def _pick_model(self) -> None:
        """Puszta /model: a szolgáltató modelljei nyílválasztóval (ha elérhető)."""
        cur = str(self.cfg.get("model") or "")
        models: list[str] = []
        # Injektált olvasó = teszt/script: nincs felugró lista, csak kiírás.
        if self._read_input is None:
            models = api.list_models(str(self.cfg.get("base_url") or ""), self.api_key or cfgmod.resolve_api_key())
        if models:
            picked = _choose_from_models(cur, models)
            if picked:
                if picked != cur:
                    self._set_config("model", picked)
                    self.console.line(i18n.t("tui.model_set", model=picked))
                else:
                    self.console.line(i18n.t("tui.model_now", model=cur))
                return
            self.console.line(i18n.t("tui.models_available", models=", ".join(models)))
        self.console.line(i18n.t("tui.model_now", model=cur or "?"))

    def command(self, text: str) -> None:
        cmd, _, rest = text.partition(" ")
        cmd = cmd.lower()
        rest = rest.strip()
        if cmd in ("/help", "/h", "/?"):
            self.console.line(i18n.t("tui.help"))
        elif cmd == "/model":
            if rest:
                self._set_config("model", rest)
                self.console.line(i18n.t("tui.model_set", model=rest))
            else:
                self._pick_model()
        elif cmd == "/system":
            if rest:
                self._set_config("system", rest)
                self.agent.set_system_extra(rest)
                self.console.line(i18n.t("tui.system_set"))
            else:
                self.console.line(i18n.t("tui.system_now", text=str(self.cfg.get("system") or "—")))
        elif cmd == "/name":
            if rest:
                self._set_config("name", rest)
                self._rebuild_system()
                self.console.line(i18n.t("tui.name_set", name=rest))
            else:
                self.console.line(i18n.t("tui.name_set", name=self.cfg.get("name") or "Ninsaba"))
        elif cmd == "/base-url":
            if rest:
                self._set_config("base_url", rest)
                self.console.line(i18n.t("tui.base_url_set", url=rest))
            else:
                self.console.line(i18n.t("tui.base_url_now", url=self.cfg.get("base_url") or "—"))
        elif cmd == "/cwd":
            if rest:
                target = Path(rest).expanduser()
                if not target.is_absolute():
                    target = self.agent.cwd / target
                target = target.resolve()
                if target.is_dir():
                    self.agent.cwd = target
                    self.agent.ctx.cwd = target
                    self._rebuild_system()
                    self.console.line(i18n.t("tui.cwd_set", cwd=str(target)))
                else:
                    self.console.line(i18n.t("tui.cwd_bad", path=str(target)))
            else:
                self.console.line(i18n.t("tui.cwd_now", cwd=str(self.agent.cwd)))
        elif cmd == "/ask":
            self._set_config("permission_mode", "ask")
            self.console.line(i18n.t("tui.gate_set", gate=i18n.t("tui.gate_ask")))
        elif cmd == "/yolo":
            self._set_config("permission_mode", "full")
            self.console.line(i18n.t("tui.gate_set", gate=i18n.t("tui.gate_full")))
        elif cmd == "/clear":
            self._clear_conversation()
            self.console.line(i18n.t("tui.cleared"))
        elif cmd == "/copy":
            self.cmd_copy()
        elif cmd == "/init":
            try:
                run_wizard(init=True)
            except WizardAborted as e:
                self.console.line(f"[!] {e}")
            fresh = cfgmod.load_config()
            for k, v in fresh.items():
                if k != "permission_mode":
                    self.cfg[k] = v
            self.console.line(i18n.t("tui.init_done"))
        elif cmd == "/memory":
            self.cmd_memory()
        elif cmd == "/compact":
            self.cmd_compact()
        elif cmd == "/sessions":
            self.cmd_sessions()
        else:
            self.console.line(i18n.t("tui.cmd_unknown", cmd=cmd))

    def _clear_conversation(self) -> None:
        """A beszélgetés törlése: a régi napló megmarad, az új üzenetek új naplóba mennek."""
        from .agent import Agent as _Agent  # noqa: F401 — csak a típus miatt

        old_sid = self.agent.session_id
        self.agent.messages = [{"role": "system", "content": self.agent.build_system_prompt()}]
        self.agent.session_id = sessmod.new_session_id()
        self.agent._journaled = 1
        self.agent._compacted_turn = -1
        self.agent._last_tool_key = None
        self.agent._last_tool_count = 0
        self.agent._turn_no = 0
        self.agent._write_meta()
        sessmod.write_pid_record(self.agent.session_id, cwd=str(self.agent.cwd), model=str(self.cfg.get("model") or ""))
        self._last_answer = ""
        if old_sid and sessmod.turns_in(old_sid) > 0:
            self.console.line(i18n.t("tui.cleared_old", session=old_sid))

    def cmd_copy(self) -> None:
        if not self._last_answer:
            self.console.line(i18n.t("tui.nothing_to_copy"))
            return
        if copy_to_clipboard(self._last_answer, self.console):
            self.console.line(i18n.t("tui.copied"))
        else:
            self.console.line(i18n.t("tui.copy_failed"))

    def cmd_memory(self) -> None:
        path = cfgmod.resolve_memory_path(self.cfg)
        auto = cfgmod.auto_memory_file()
        self.console.line(i18n.t("tui.memory_path", path=str(path)))
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            if text.strip():
                self.console.line(text[:2000] + ("…" if len(text) > 2000 else ""))
            else:
                self.console.line(i18n.t("tui.memory_empty"))
        else:
            self.console.line(i18n.t("tui.memory_empty"))
        self.console.line(i18n.t("tui.memory_auto_path", path=str(auto)))

    def cmd_compact(self) -> None:
        if self.agent.force_compact():
            self.console.line(i18n.t("tui.compact_done"))
        else:
            self.console.line(i18n.t("tui.compact_none"))

    def cmd_sessions(self) -> None:
        if self._read_input is None and self.console.tty:
            self.open_sessions_center()
            return
        rows = sessmod.list_sessions()
        if not rows:
            self.console.line(i18n.t("tui.sessions_empty"))
            return
        self.console.line(i18n.t("tui.sessions_head"))
        for r in rows[:20]:
            self.console.line(f"  {r['session']}  {r['turns']}×  {r['model']}  {r['preview'][:50]}")

    def open_sessions_center(self) -> None:
        """A munkamenet-parancsközpont megnyitása beszélgetés közben (/sessions vagy ←)."""
        from .sessions_ui import run_sessions_ui

        result = run_sessions_ui()
        if not result:
            return
        action, sid = result
        if action == "new":
            self._clear_conversation()
        elif action == "open" and sid:
            self._switch_session(sid)

    def _switch_session(self, sid: str) -> None:
        """Átváltás egy mentett munkamenetre (a mostani naplója megmarad)."""
        if sid == self.agent.session_id:
            self.console.line(i18n.t("tui.session_now", session=sid))
            return
        meta, messages = sessmod.read_journal(sid)
        if meta is None and not messages:
            self.console.line(self.styler.paint(i18n.t("tui.session_missing", session=sid), "red"))
            return
        ag = self.agent
        ag.session_id = sid
        ag.messages = [{"role": "system", "content": ag.build_system_prompt()}] + [
            m for m in messages if m.get("role") != "system"
        ]
        ag._journaled = len(ag.messages)
        ag._compacted_turn = -1
        ag._last_tool_key = None
        ag._last_tool_count = 0
        ag._partial = []
        ag._turn_no = sessmod.turns_in(sid)
        self._last_answer = ""
        sessmod.write_pid_record(sid, cwd=str(ag.cwd), model=str(self.cfg.get("model") or ""))
        self.console.line(i18n.t("tui.session_switched", session=sid, turns=ag._turn_no))

    # --- kilépés ------------------------------------------------------------

    def finish(self) -> None:
        self.console.line(i18n.t("tui.bye", session=self.agent.session_id))
        if not self.cfg.get("memory_enabled", True) or not self.cfg.get("auto_memory", True):
            return
        if sessmod.turns_in(self.agent.session_id) == 0:
            # üres munkamenet: nincs mit kivonni, de többé ne is próbálja
            _mark_empty(self.agent.session_id)
            return
        if not str(self.cfg.get("base_url") or "").strip():
            return
        self.console.line(i18n.t("tui.memory_run"))
        try:
            facts = automemory.extract_pending(
                self.cfg,
                self.api_key,
                stream_fn=self._extract_stream_fn,
                session_id=self.agent.session_id,
                notify=self.console.line,
            )
        except Exception as e:  # noqa: BLE001 — a kivonat hibája sose törje a kilépést
            self.console.line(i18n.t("tui.auto_memory_error", err=type(e).__name__))
            return
        if facts:
            self.console.line(i18n.t("tui.memory_added", n=len(facts), path=str(cfgmod.auto_memory_file())))
        else:
            self.console.line(i18n.t("tui.memory_none_added"))


def _mark_empty(session_id: str) -> None:
    state = automemory._load_state()
    done = state.setdefault("done", {})
    if session_id not in done:
        done[session_id] = {"ts": time.time(), "facts": 0, "note": "no turns"}
        automemory._save_state(state)


def catch_up_auto_memory(
    cfg: dict[str, Any],
    api_key: str,
    console: Console | None = None,
    exclude: str | None = None,
) -> None:
    """Indításkor: a korábban kimaradt (pl. bezárt ablak) munkamenetek kivonata.

    `exclude`: az ÉPPEN induló (saját) munkamenet — különben 0 turnnel
    „no turns” jelölést kapna, és a kilépéskori kivonat kihagyná (élő próbában mért hiba).
    """
    if not cfg.get("memory_enabled", True) or not cfg.get("auto_memory", True):
        return
    if not str(cfg.get("base_url") or "").strip():
        return
    try:
        facts = automemory.extract_pending(
            cfg,
            api_key,
            exclude=({exclude} if exclude else None),
            notify=(console.line if console else None),
        )
    except Exception:  # noqa: BLE001
        return
    if facts and console:
        console.line(i18n.t("tui.memory_catchup", n=len(facts)))
