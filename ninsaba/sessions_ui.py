"""Munkamenet-parancsközpont — terminálon belüli képernyő (prompt_toolkit).

Bal oldal: a munkamenetek listája (futó munkamenet jelöléssel).
Jobb oldal: a kijelölt munkamenet részletei.
Billentyűk: ↑/↓ mozgás · Enter megnyitás · n új · r átnevezés · d kuka · u visszaállítás ·
Tab szűrő (összes / 24 óra / futó) · / keresés · g csoportosítás mappa szerint ·
? súgó · q kilépés.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from . import i18n, session as sessmod
from .themes import Styler, get_theme

SCOPES = ("all", "today", "running")
VISIBLE_ROWS = 14


def _as_lines(frags: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """(stílus, szöveg) darabok SORONKÉNT: a FormattedTextControl csak a '\\n' jelet
    tekinti sortörésnek — a csupasz darabok egyetlen folyó sorba olvadnának össze."""
    return [
        (style, text + ("\n" if i < len(frags) - 1 else ""))
        for i, (style, text) in enumerate(frags)
    ]


class SessionsUI:
    def __init__(self, rows: list[dict[str, Any]] | None = None):
        self.rows = rows if rows is not None else sessmod.list_sessions()
        self.selected = 0
        self.scope_idx = 0
        self.group = False
        self.query = ""
        self.input_mode: str | None = None
        self.input_text = ""
        self.show_help = False
        self.result: tuple[str, str | None] | None = None
        self.status = ""
        self._last_trashed: str | None = None
        self.styler = Styler(get_theme("tokyo-night"), enabled=True)
        self._last_reload = time.monotonic()

    # --- állapot ------------------------------------------------------------

    def _maybe_reload(self, min_interval: float = 1.0) -> None:
        """1 mp-enként a lemezről frissítjük a listát (0 API-hívás), a kijelölés marad."""
        now = time.monotonic()
        if now - self._last_reload < min_interval:
            return
        self._last_reload = now
        cur = self.current()
        cur_sid = cur["session"] if cur else None
        self.rows = sessmod.list_sessions()
        if cur_sid:
            for i, r in enumerate(self.filtered()):
                if r["session"] == cur_sid:
                    self.selected = i
                    break

    @property
    def scope(self) -> str:
        return SCOPES[self.scope_idx]

    def filtered(self) -> list[dict[str, Any]]:
        rows = list(self.rows)
        if self.scope == "today":
            cutoff = time.time() - 86_400
            rows = [r for r in rows if r.get("mtime", 0) >= cutoff]
        elif self.scope == "running":
            rows = [r for r in rows if r.get("running")]
        if self.query:
            q = self.query.lower()
            def hay(r: dict[str, Any]) -> str:
                return " ".join(
                    str(r.get(k) or "") for k in ("title", "session", "preview", "cwd", "model")
                ).lower()
            rows = [r for r in rows if q in hay(r)]
        if self.group:
            rows.sort(key=lambda r: (str(r.get("cwd") or ""), -float(r.get("mtime") or 0)))
        return rows

    def current(self) -> dict[str, Any] | None:
        rows = self.filtered()
        if not rows:
            return None
        if self.selected >= len(rows):
            self.selected = len(rows) - 1
        if self.selected < 0:
            self.selected = 0
        return rows[self.selected]

    def move(self, delta: int) -> None:
        rows = self.filtered()
        if not rows:
            self.selected = 0
            return
        self.selected = max(0, min(len(rows) - 1, self.selected + delta))

    def cycle_scope(self) -> None:
        self.scope_idx = (self.scope_idx + 1) % len(SCOPES)
        self.selected = 0

    def toggle_group(self) -> None:
        self.group = not self.group
        self.selected = 0

    def set_query(self, q: str) -> None:
        self.query = q.strip()
        self.selected = 0

    # --- műveletek ----------------------------------------------------------

    def do_open(self) -> None:
        cur = self.current()
        if cur:
            self.result = ("open", cur["session"])

    def do_new(self) -> None:
        self.result = ("new", None)

    def do_rename(self, title: str) -> bool:
        cur = self.current()
        if not cur or not title.strip():
            return False
        ok = sessmod.rename_session(cur["session"], title)
        if ok:
            cur["title"] = title.strip()[:120]
            self.status = i18n.t("sessions.renamed", title=title.strip())
        return ok

    def do_trash(self) -> bool:
        cur = self.current()
        if not cur:
            return False
        if cur.get("running") or cur["session"] in sessmod.running_sessions():
            self.status = i18n.t("sessions.trash_running")
            return False
        dst = sessmod.trash_session(cur["session"])
        if not dst:
            return False
        self.rows = [r for r in self.rows if r["session"] != cur["session"]]
        self.current()
        self._last_trashed = dst.name
        self.status = i18n.t("sessions.trashed", name=dst.name)
        return True

    def do_restore(self) -> bool:
        """A legutóbb kukázott munkamenet visszaállítása (ha az nincs meg, a legfrissebb kukázotté)."""
        names: list[str] = []
        if self._last_trashed:
            names.append(self._last_trashed)
        for p in sessmod.list_trash():
            if p.name not in names:
                names.append(p.name)
        for name in names:
            sid = sessmod.restore_session(name)
            if sid:
                self._last_trashed = None
                self.rows = sessmod.list_sessions()
                for i, r in enumerate(self.filtered()):
                    if r["session"] == sid:
                        self.selected = i
                        break
                self.status = i18n.t("sessions.restored", session=sid)
                return True
        self.status = i18n.t("sessions.trash_empty")
        return False

    # --- megjelenítés -------------------------------------------------------

    def left_lines(self) -> list[tuple[str, str]]:
        """(stílus, szöveg) sorok — a bal oldali listához."""
        self._maybe_reload()
        rows = self.filtered()
        out: list[tuple[str, str]] = []
        if not rows:
            return [("class:dim", i18n.t("sessions.empty"))]
        start = 0
        if self.selected >= VISIBLE_ROWS:
            start = self.selected - VISIBLE_ROWS + 1
        last_cwd = None
        for i in range(start, min(len(rows), start + VISIBLE_ROWS)):
            r = rows[i]
            if self.group and r.get("cwd") != last_cwd:
                last_cwd = r.get("cwd")
                out.append(("class:header", f"▸ {last_cwd or '?'}"))
            label = r.get("title") or (r.get("preview") or r["session"])[:40]
            run = " [● fut]" if r.get("running") else ""
            line = f"{'▶' if i == self.selected else ' '} {r['session']}  {r.get('turns', 0)}×  {label[:38]}{run}"
            out.append(("class:selected" if i == self.selected else "", line))
        return _as_lines(out)

    def right_lines(self) -> list[tuple[str, str]]:
        self._maybe_reload()
        cur = self.current()
        if not cur:
            return [("class:dim", i18n.t("sessions.no_details"))]
        try:
            when = datetime.fromtimestamp(float(cur.get("mtime") or 0)).strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError, OSError):
            when = "?"
        state = i18n.t("sessions.state_running", pid=cur.get("pid")) if cur.get("running") else i18n.t("sessions.state_idle")
        lines = [
            ("class:header", i18n.t("sessions.detail_title")),
            ("", f"{i18n.t('sessions.f_session')}: {cur['session']}"),
            ("", f"{i18n.t('sessions.f_title')}: {cur.get('title') or '—'}"),
            ("class:run" if cur.get("running") else "", f"{i18n.t('sessions.f_state')}: {state}"),
            ("", f"{i18n.t('sessions.f_when')}: {when}"),
            ("", f"{i18n.t('sessions.f_turns')}: {cur.get('turns', 0)}"),
            ("", f"{i18n.t('sessions.f_model')}: {cur.get('model') or '—'}"),
            ("", f"{i18n.t('sessions.f_cwd')}: {cur.get('cwd') or '—'}"),
            ("", f"{i18n.t('sessions.f_preview')}: {(cur.get('preview') or '—')[:60]}"),
        ]
        try:
            u = sessmod.session_usage(cur["session"])
        except Exception:  # noqa: BLE001
            u = {"prompt": 0, "completion": 0, "cached": 0, "requests": 0}
        if u["requests"]:
            lines.append(
                (
                    "",
                    f"{i18n.t('sessions.f_tokens')}: "
                    + i18n.t(
                        "sess.tokens",
                        prompt=u["prompt"],
                        completion=u["completion"],
                        cached=u["cached"],
                        requests=u["requests"],
                    ),
                )
            )
        lines += [
            ("class:dim", ""),
            ("class:dim", i18n.t("sessions.detail_hint")),
        ]
        return _as_lines(lines)

    def footer_text(self) -> str:
        if self.input_mode == "search":
            return f"{i18n.t('sessions.search_prompt')}{self.input_text}"
        if self.input_mode == "rename":
            return f"{i18n.t('sessions.rename_prompt')}{self.input_text}"
        mode = f"{i18n.t('sessions.scope')}: {i18n.t('sessions.scope_' + self.scope)}"
        if self.query:
            mode += f" · /{self.query}"
        if self.group:
            mode += f" · {i18n.t('sessions.group_on')}"
        extra = (" " + self.status) if self.status else ""
        return f"{i18n.t('sessions.keys')} │ {mode}{extra}"

    def help_text(self) -> str:
        return i18n.t("sessions.help")

    # --- prompt_toolkit alkalmazás -----------------------------------------

    def build_app(self):
        from prompt_toolkit.application import Application
        from prompt_toolkit.buffer import Buffer
        from prompt_toolkit.filters import Condition
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.layout import ConditionalContainer, HSplit, Layout, VSplit, Window
        from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
        from prompt_toolkit.styles import Style
        from prompt_toolkit.widgets import Frame

        style = Style.from_dict(
            {
                "selected": "bg:#3b4261 fg:#c0caf5 bold",
                "header": "fg:#7aa2f7 bold",
                "dim": "fg:#565f89",
                "run": "fg:#9ece6a bold",
                "footer": "fg:#7dcfff",
            }
        )
        kb = KeyBindings()  # a LISTA ablaka kapja (az input mező saját szerkesztést kap)

        @kb.add("up")
        @kb.add("k")
        def _up(event):  # noqa: ANN001
            self.move(-1)

        @kb.add("down")
        @kb.add("j")
        def _down(event):  # noqa: ANN001
            self.move(1)

        @kb.add("enter")
        def _enter(event):  # noqa: ANN001
            self.do_open()
            event.app.exit(result=self.result)

        @kb.add("n")
        def _new(event):  # noqa: ANN001
            self.do_new()
            event.app.exit(result=self.result)

        @kb.add("r")
        def _rename(event):  # noqa: ANN001
            self._start_input(event, "rename")

        @kb.add("d")
        def _trash(event):  # noqa: ANN001
            self.do_trash()

        @kb.add("u")
        def _restore(event):  # noqa: ANN001
            self.do_restore()

        @kb.add("/")
        def _search(event):  # noqa: ANN001
            self._start_input(event, "search")

        @kb.add("tab")
        def _scope(event):  # noqa: ANN001
            self.cycle_scope()

        @kb.add("g")
        def _group(event):  # noqa: ANN001
            self.toggle_group()

        @kb.add("?")
        def _help(event):  # noqa: ANN001
            self.show_help = not self.show_help

        @kb.add("q")
        @kb.add("c-c")
        @kb.add("escape")
        def _quit(event):  # noqa: ANN001
            self.result = None
            event.app.exit(result=None)

        input_buffer = Buffer(name="input", multiline=False)

        def _accept_input(buf) -> None:
            text = buf.text
            mode = self.input_mode
            buf.text = ""
            self.input_mode = None
            if mode == "search":
                self.set_query(text)
            elif mode == "rename":
                self.do_rename(text)
            self._focus_list()

        input_buffer.accept_handler = _accept_input

        kb_input = KeyBindings()

        @kb_input.add("escape")
        @kb_input.add("c-c")
        def _cancel_input(event):  # noqa: ANN001
            self.input_buffer_ref.text = ""
            self.input_mode = None
            self._focus_list()

        self.input_buffer_ref = input_buffer
        self._list_control = FormattedTextControl(
            lambda: self.left_lines(), key_bindings=kb, focusable=True
        )
        left_window = Window(self._list_control, width=60)
        right_window = Window(
            FormattedTextControl(lambda: self.right_lines()),
            width=None,
        )
        pane = VSplit(
            [
                Frame(left_window, title=i18n.t("sessions.frame_list")),
                Frame(right_window, title=i18n.t("sessions.frame_details")),
            ]
        )
        footer = Window(
            FormattedTextControl(lambda: [("class:footer", self.footer_text())]), height=1
        )
        help_window = ConditionalContainer(
            Window(FormattedTextControl(lambda: [("", self.help_text())]), height=8),
            filter=Condition(lambda: self.show_help),
        )
        input_window = ConditionalContainer(
            Window(BufferControl(buffer=input_buffer, key_bindings=kb_input), height=1),
            filter=Condition(lambda: self.input_mode is not None),
        )
        root = HSplit(
            [
                Window(
                    FormattedTextControl(lambda: [("class:header", i18n.t("sessions.title"))]),
                    height=1,
                ),
                help_window,
                pane,
                footer,
                input_window,
            ]
        )
        layout = Layout(root)
        self._layout = layout
        self._left_window = left_window
        app = Application(layout=layout, full_screen=True, style=style, refresh_interval=1.0)
        self.app = app
        layout.focus(left_window)
        return app

    def _focus_list(self) -> None:
        try:
            self._layout.focus(self._left_window)
        except Exception:  # noqa: BLE001
            pass

    def _start_input(self, event, mode: str) -> None:
        self.input_mode = mode
        self.input_text = ""
        self.input_buffer_ref.text = ""
        event.app.layout.focus(self.input_buffer_ref)


def run_sessions_ui() -> tuple[str, str | None] | None:
    """A parancsközpont futtatása. Visszaad: ('open', session) / ('new', None) / None."""
    try:
        ui = SessionsUI()
        app = ui.build_app()
        app.run()
        return ui.result
    except Exception:  # noqa: BLE001 — pl. nincs TTY vagy prompt_toolkit
        return None
