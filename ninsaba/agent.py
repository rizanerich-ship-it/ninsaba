"""Az agent: system-prompt, tool-kör, események, előzmény-tömörítés.

A futási hurok: user → API (stream) → tool-hívások → tool-eredmények → API …,
amíg az asszisztens már nem hív toolt (vagy el nem érjük a max_rounds-t).
"""
from __future__ import annotations

import json
import platform
import sys
import time
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Callable

from . import api
from . import config as cfgmod
from . import i18n, tools
from .history import (
    SUMMARY_SYSTEM_PROMPT,
    compact_history,
    history_size,
    prune_history,
)

MEMORY_TAGS = ("<ninsaba_memory>", "</ninsaba_memory>")
REPEAT_GUARD_MSG = (
    "ERROR: the same tool call ({name}) with the same arguments was already made {n} times in a row; "
    "it was NOT executed. Do not repeat it — take a different step or answer the user."
)
BAD_ARGS_MSG = "ERROR: invalid JSON tool arguments: {raw}"
PROJECT_FILES = ("NINSABA.md", "AGENTS.md")
PROJECT_MAX_BYTES = 16_384


class Hooks:
    """A felület felé menő események (mind opcionális)."""

    def __init__(self) -> None:
        self.on_text: Callable[[str], None] | None = None
        self.on_tool_call: Callable[[str, dict[str, Any]], None] | None = None
        self.on_tool_result: Callable[[str, dict[str, Any], str], None] | None = None
        self.on_retry: Callable[[int, int, float, bool], None] | None = None
        self.on_notice: Callable[[str], None] | None = None
        self.on_state: Callable[[str], None] | None = None
        # approve(name, args) -> döntés: "y" = egyszer, "a" = ebben a munkamenetben mindig,
        # "m" = mindig (a configba mentve), "n" = elutasítva
        self.approve: Callable[[str, dict[str, Any]], str] | None = None

    def call(self, name: str, *args: Any) -> Any:
        fn = getattr(self, name, None)
        if fn is not None:
            try:
                return fn(*args)
            except Exception:  # noqa: BLE001 — a felület hibája ne törje az agentet
                return None
        return None


class AgentError(RuntimeError):
    pass


def load_project_instructions(cwd: Path) -> tuple[str, str | None, str | None]:
    """(tartalom, fájlnév, figyelmeztetés) — NINSABA.md / AGENTS.md a munkakönyvtárban."""
    for name in PROJECT_FILES:
        p = cwd / name
        if p.is_file():
            try:
                data = p.read_bytes()
            except OSError as e:
                return "", str(p), f"{p}: {e}"
            warn = None
            if len(data) > PROJECT_MAX_BYTES:
                warn = i18n.t("agent.project_too_large", path=str(p), n=len(data))
                data = data[:PROJECT_MAX_BYTES]
            return data.decode("utf-8", errors="replace").strip(), str(p), warn
    return "", None, None


def format_usage(round_no: int, usage: api.Usage, *, prices: Any = None, tag: str = "") -> str:
    parts = [i18n.t("agent.round", n=round_no)] if not tag else [tag]
    parts.append(f"prompt={usage.prompt_tokens}")
    if usage.cached_tokens is not None:
        parts.append(f"cache={usage.cached_tokens}")
    parts.append(f"out={usage.completion_tokens}")
    cost = api.estimate_cost(usage, prices)
    if cost is not None:
        parts.append(f"~${cost:.4f}")
    return i18n.t("agent.usage_line", parts=" · ".join(parts))


class Agent:
    def __init__(
        self,
        cfg: dict[str, Any],
        *,
        api_key: str = "",
        cwd: Path | str | None = None,
        session_id: str | None = None,
        hooks: Hooks | None = None,
        resume_messages: list[dict[str, Any]] | None = None,
        stream_fn: Callable[..., api.ChatResult] | None = None,
    ):
        self.cfg = cfg
        self.api_key = api_key
        self.cwd = Path(cwd or Path.cwd()).resolve()
        self.hooks = hooks or Hooks()
        self.stream_fn = stream_fn or api.stream_chat
        self.session_id = session_id or self._new_session()
        self.ctx = tools.ToolContext(
            self.cwd,
            max_output_chars=int(cfg.get("tool_output_max_chars") or tools.DEFAULT_TOOL_MAX_CHARS),
            bash_timeout_sec=int(cfg.get("bash_timeout_sec") or tools.DEFAULT_BASH_TIMEOUT_SEC),
            bg_dir=cfgmod.data_dir() / "bg",
        )
        self.tools_disabled = False
        self.always_allowed: set[str] = {str(x) for x in (cfg.get("always_allow_tools") or []) if x}
        self.session_warnings: list[str] = []
        self._journaled = 0
        self._last_tool_key: str | None = None
        self._last_tool_count = 0
        self._compacted_turn = -1
        self._partial: list[str] = []
        self._turn_no = 0
        # statisztika a sor alatti sávhoz (bottom_toolbar)
        self.last_usage: api.Usage | None = None
        self.total_prompt = 0
        self.total_completion = 0
        self.total_cached = 0
        self.total_requests = 0
        self.last_round = 0
        self.last_turn_seconds = 0.0
        self._turn_start = 1
        system = self.build_system_prompt()
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
        if resume_messages:
            self.messages.extend(m for m in resume_messages if m.get("role") != "system")
        self._persist_new()
        if resume_messages is None:
            self._write_meta()

    # --- napló --------------------------------------------------------------

    def _new_session(self) -> str:
        from . import session

        return session.new_session_id()

    def _write_meta(self) -> None:
        from . import session

        session.write_meta(
            self.session_id,
            cwd=str(self.cwd),
            model=str(self.cfg.get("model") or ""),
            name=str(self.cfg.get("name") or ""),
            base_url=str(self.cfg.get("base_url") or ""),
        )

    def _persist_new(self) -> None:
        from . import session

        for msg in self.messages[self._journaled :]:
            if msg.get("role") == "system":
                continue
            session.append_message(self.session_id, msg, self._turn_no)
        self._journaled = len(self.messages)

    # --- system prompt ------------------------------------------------------

    def build_system_prompt(self) -> str:
        cfg = self.cfg
        name = str(cfg.get("name") or "Ninsaba")
        parts: list[str] = []
        parts.append(
            f"You are {name}, a coding assistant running in the Ninsaba command-line tool.\n"
            "You can read and edit files, search the workspace, and run shell commands with the provided tools.\n"
            "Be concise and precise. Verify with the tools before claiming anything about the codebase; "
            "if you are unsure, say so. Prefer small, targeted edits (str_replace) over rewriting whole files."
        )
        parts.append(
            "<env>\n"
            f"working_directory: {self.cwd}\n"
            f"date: {date.today().isoformat()}\n"
            f"platform: {sys.platform} ({platform.system()})\n"
            "</env>"
        )
        memory, warns = cfgmod.load_memory_files(cfg)
        self.session_warnings.extend(warns)
        if memory:
            parts.append(MEMORY_TAGS[0] + "\n" + memory + "\n" + MEMORY_TAGS[1])
        instr, path, warn = load_project_instructions(self.cwd)
        if warn:
            self.session_warnings.append(warn)
        if instr:
            parts.append(f'<project_instructions source="{path}">\n{instr}\n</project_instructions>')
        extra = str(cfg.get("system") or "").strip()
        if extra:
            parts.append("<extra_instructions>\n" + extra + "\n</extra_instructions>")
        return "\n\n".join(parts)

    # --- futás --------------------------------------------------------------

    @property
    def permission_mode(self) -> str:
        return cfgmod.resolve_permission_mode(self.cfg) or "ask"

    def reset_tools(self) -> None:
        self.tools_disabled = False

    def run_turn(self, user_text: str) -> str | None:
        """Egy felhasználói kör: addig megy, amíg az asszisztens nem hív toolt.

        Visszaad: az utolsó asszisztens-szöveg (vagy None, ha elfogytak a körök
        / hiba történt). A kivételt (APIError) a hívó kapja meg.
        """
        self._turn_no += 1
        turn_started = time.monotonic()
        self.messages.append({"role": "user", "content": user_text})
        self._turn_start = len(self.messages) - 1
        self._persist_new()
        max_rounds = max(1, int(self.cfg.get("max_rounds") or 300))
        last_text = ""
        try:
            return self._run_rounds(max_rounds, last_text)
        finally:
            self.last_turn_seconds = time.monotonic() - turn_started

    def _run_rounds(self, max_rounds: int, last_text: str) -> str | None:
        for round_no in range(1, max_rounds + 1):
            self._maybe_compact(round_no)
            self.hooks.call("on_state", "thinking")
            self._partial = []
            try:
                result = self._call_api(round_no)
            except KeyboardInterrupt:
                # a már megkapott rész megmarad (a naplóban is)
                partial = "".join(self._partial)
                if partial:
                    self.messages.append({"role": "assistant", "content": partial})
                    self._persist_new()
                raise
            finally:
                self.hooks.call("on_state", "idle")
            self._partial = []
            self.last_round = round_no
            if result.usage:
                self.last_usage = result.usage
                self.total_prompt += result.usage.prompt_tokens
                self.total_completion += result.usage.completion_tokens
                self.total_cached += result.usage.cached_tokens or 0
            self.total_requests += 1
            if result.usage:
                from . import session as _sess

                _sess.append_usage(
                    self.session_id,
                    {
                        "prompt_tokens": result.usage.prompt_tokens,
                        "completion_tokens": result.usage.completion_tokens,
                        "cached_tokens": result.usage.cached_tokens,
                    },
                    round_no,
                )
            if result.usage and self.cfg.get("show_token_usage", True):
                self.hooks.call(
                    "on_notice",
                    format_usage(round_no, result.usage, prices=self.cfg.get("prices")),
                )
            assistant_msg: dict[str, Any] = {"role": "assistant", "content": result.text or ""}
            if result.tool_calls:
                assistant_msg["tool_calls"] = result.tool_calls
            self.messages.append(assistant_msg)
            self._persist_new()
            if result.text:
                last_text = result.text
            if not result.tool_calls:
                return result.text or ""
            self.hooks.call("on_state", "tool")
            for tc in result.tool_calls:
                tool_msg = self._execute_tool_call(tc)
                self.messages.append(tool_msg)
                self._persist_new()
            self.hooks.call("on_state", "idle")
        self.hooks.call("on_notice", i18n.t("agent.max_rounds", n=max_rounds))
        return last_text or None

    # --- API hívás ----------------------------------------------------------

    def _on_chunk(self, chunk: str) -> None:
        self._partial.append(chunk)
        self.hooks.call("on_text", chunk)

    def set_system_extra(self, text: str) -> None:
        """A config `system` mezőjének beállítása és a system-prompt újraépítése."""
        self.cfg["system"] = text
        self.messages[0] = {"role": "system", "content": self.build_system_prompt()}

    def force_compact(self) -> bool:
        """Azonnali tömörítés (a /compact parancshoz), plafon alatt is.

        Visszaad: történt-e változás."""
        before_len = len(self.messages)
        before_size = history_size(self.messages)
        self._maybe_compact(round_no=0, force=True)
        return len(self.messages) != before_len or history_size(self.messages) != before_size

    def _call_api(self, round_no: int) -> api.ChatResult:
        cfg = self.cfg
        attempt_tools = not self.tools_disabled
        while True:
            kwargs: dict[str, Any] = dict(
                api_key=self.api_key,
                base_url=str(cfg.get("base_url") or ""),
                model=str(cfg.get("model") or ""),
                messages=self.messages,
                temperature=float(cfg.get("temperature", 0.2)),
                max_tokens=int(cfg.get("max_tokens") or 8192),
                first_timeout_ms=int(cfg.get("stream_first_ms") or 60_000),
                idle_timeout_ms=int(cfg.get("stream_idle_ms") or 90_000),
                max_retries=int(cfg.get("stream_max_retries") or 5),
                on_text=self._on_chunk,
                on_retry=lambda a, m, w, partial: self.hooks.call("on_retry", a, m, w, partial),
            )
            if attempt_tools:
                kwargs["tools"] = tools.TOOL_SCHEMAS
            try:
                return self.stream_fn(**kwargs)
            except api.APIError as e:
                msg = str(e)
                if e.status == 400 and attempt_tools and "tool" in msg.lower():
                    # a szolgáltató nem támogatja a tool-hívásokat: próbáljuk nélküle
                    self.tools_disabled = True
                    attempt_tools = False
                    self.hooks.call("on_notice", i18n.t("agent.tools_unsupported"))
                    continue
                raise

    # --- tool-kezelés -------------------------------------------------------

    def _repeat_guard(self, name: str, args: dict[str, Any]) -> str | None:
        limit = int(self.cfg.get("tool_repeat_limit") or 3)
        if limit <= 0:
            return None
        try:
            key = name + "|" + json.dumps(args, sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError):
            key = name + "|" + repr(args)
        if key == self._last_tool_key:
            self._last_tool_count += 1
        else:
            self._last_tool_key = key
            self._last_tool_count = 1
        if self._last_tool_count >= limit:
            return REPEAT_GUARD_MSG.format(name=name, n=self._last_tool_count)
        return None

    def _ask_approval(self, name: str, args: dict[str, Any]) -> str:
        if name in self.always_allowed:
            return "y"
        approve = self.hooks.approve
        if approve is None:
            return "n"
        decision = str(approve(name, args) or "n").strip().lower()
        if decision not in ("y", "a", "m", "n"):
            decision = "n"
        if decision == "a":
            self.always_allowed.add(name)
        elif decision == "m":
            # MINDIG: elmentve a configba → a következő munkamenetben is engedve
            self.always_allowed.add(name)
            try:
                cfgmod.save_config_value(
                    "always_allow_tools",
                    sorted(set(str(x) for x in (self.cfg.get("always_allow_tools") or [])) | self.always_allowed),
                )
            except OSError:
                pass
        return decision

    def _execute_tool_call(self, tc: dict[str, Any]) -> dict[str, Any]:
        fn = tc.get("function") or {}
        name = str(fn.get("name") or "")
        tool_call_id = str(tc.get("id") or f"call_{uuid.uuid4().hex[:8]}")
        raw_args = fn.get("arguments")
        args = tools.parse_tool_args(raw_args)
        if "_raw" in args:
            result = BAD_ARGS_MSG.format(raw=str(raw_args)[:200])
            args = {}
        else:
            guard = self._repeat_guard(name, args)
            if guard:
                result = guard
                self.hooks.call("on_notice", i18n.t("agent.repeat_guard_notice", name=name))
            else:
                decision = "y"
                if self.permission_mode == "ask" and name in tools.MUTATING and name not in self.always_allowed:
                    decision = self._ask_approval(name, args)
                if decision == "n":
                    result = i18n.t("agent.tool_rejected", name=name)
                else:
                    self.hooks.call("on_tool_call", name, args)
                    result = tools.run_tool(self.ctx, name, args)
                self.hooks.call("on_tool_result", name, args, result)
        return {"role": "tool", "tool_call_id": tool_call_id, "name": name, "content": result}

    # --- előzmény-tömörítés -------------------------------------------------

    def _maybe_compact(self, round_no: int, *, force: bool = False) -> None:
        limit = cfgmod.resolve_history_max_chars(self.cfg)
        if limit <= 0:
            return
        before = history_size(self.messages)
        if before <= limit and not force:
            return  # a plafon alatt SEMMIT nem nyúlunk (cache-barát)
        if self._compacted_turn == self._turn_no and not force:
            return
        self._compacted_turn = self._turn_no

        # 1) összefoglaló-tömörítés a modellel (körönként legfeljebb egyszer)
        low = max(1000, int(limit * cfgmod.resolve_history_low_ratio(self.cfg)))
        protect = max(1, self._turn_start)

        def summarize(text: str) -> str:
            res = self.stream_fn(
                api_key=self.api_key,
                base_url=str(self.cfg.get("base_url") or ""),
                model=str(self.cfg.get("model") or ""),
                messages=[
                    {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
                    {"role": "user", "content": text},
                ],
                temperature=0,
                max_tokens=4096,
                first_timeout_ms=int(self.cfg.get("stream_first_ms") or 60_000),
                idle_timeout_ms=int(self.cfg.get("stream_idle_ms") or 90_000),
                max_retries=2,
                include_usage=False,
            )
            return res.text or ""

        before_len = len(self.messages)
        try:
            split = compact_history(self.messages, low, protect, summarize)
        except Exception:  # noqa: BLE001 — összefoglaló-hiba → vágás
            split = None
        if split is not None:
            self._resync_after_truncation(before_len)
            self.hooks.call(
                "on_notice",
                i18n.t("agent.compacted_summary", before=before // 1000, after=history_size(self.messages) // 1000),
            )
            return

        # 2) tartalék: hiszterézises vágás az alsó vízszintig
        freed, dropped = prune_history(
            self.messages, low, protect_from=protect, keep_tail_tools=1
        )
        if freed:
            self._resync_after_truncation(before_len)
            self.hooks.call(
                "on_notice",
                i18n.t("agent.compacted_prune", before=before // 1000, after=(before - freed) // 1000, dropped=dropped),
            )

    def _resync_after_truncation(self, before_len: int) -> None:
        """Tömörítés/vágás után a kör-kezdet és a napló igazítása."""
        delta = before_len - len(self.messages)
        if delta > 0:
            self._turn_start = max(1, self._turn_start - delta)
        self._rewrite_journal()

    def _rewrite_journal(self) -> None:
        from . import session

        session.rewrite_messages(self.session_id, self.messages[1:], turn=self._turn_no)
        self._journaled = len(self.messages)
