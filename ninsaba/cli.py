"""Ninsaba parancssor-belépő."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

from . import __version__
from . import config as cfgmod
from . import i18n, session as sessmod
from .agent import Agent
from .sessions_ui import run_sessions_ui
from .tui import Console, TUI, catch_up_auto_memory
from .wizard import WizardAborted, is_interactive, run_wizard


def _eprint(*a: object) -> None:
    print(*a, file=sys.stderr)


def _ensure_permission(cfg: dict[str, Any], input_fn=input) -> str | None:
    """Ha a permission_mode nincs beállítva: interaktívan kérdez, vagy None-t ad."""
    mode = cfgmod.resolve_permission_mode(cfg)
    if mode:
        return mode
    if not is_interactive():
        _eprint(i18n.t("config.no_permission_noninteractive", file=str(cfgmod.config_file())))
        return None
    from .wizard import _ask_permission

    mode = _ask_permission(input_fn)
    cfgmod.save_config_value("permission_mode", mode)
    cfg["permission_mode"] = mode
    return mode


def cmd_init(_: argparse.Namespace) -> int:
    if not is_interactive():
        _eprint(i18n.t("config.no_permission_noninteractive", file=str(cfgmod.config_file())))
        return 2
    try:
        run_wizard(init=True)
    except WizardAborted as e:
        _eprint(f"[!] {e}")
        return 1
    return 0


def cmd_list(_: argparse.Namespace) -> int:
    rows = sessmod.list_sessions()
    if not rows:
        print(i18n.t("tui.sessions_empty"))
        return 0
    print(i18n.t("tui.sessions_head"))
    for r in rows[:40]:
        print(f"  {r['session']}  {r['turns']}×  {r['model']}  {r['preview'][:60]}")
    return 0


def _find_session(prefix: str) -> str | None:
    rows = sessmod.list_sessions()
    exact = [r["session"] for r in rows if r["session"] == prefix]
    if exact:
        return exact[0]
    hits = [r["session"] for r in rows if r["session"].startswith(prefix)]
    return hits[0] if len(hits) == 1 else None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ninsaba",
        description="Ninsaba — szolgáltató-független coding CLI (OpenAI-kompatibilis API)",
    )
    p.add_argument("--version", action="store_true", help=i18n.t("cli.help_version"))
    p.add_argument("--init", action="store_true", help=i18n.t("cli.help_init"))
    p.add_argument("-c", "--continue", dest="cont", action="store_true", help=i18n.t("cli.help_continue"))
    p.add_argument("--resume", metavar="ID", help=i18n.t("cli.help_resume"))
    p.add_argument("--list", action="store_true", help=i18n.t("cli.help_list"))
    p.add_argument("--config-dir", metavar="DIR", help=i18n.t("cli.help_config_dir"))
    p.add_argument("task", nargs="*", help=i18n.t("cli.help_task"))
    return p


def _load_resume(session_id: str) -> tuple[str, list[dict[str, Any]]] | None:
    meta, messages = sessmod.read_journal(session_id)
    if meta is None and not messages:
        return None
    return session_id, messages


def _apply_config_dir(argv: list[str]) -> list[str]:
    """--config-dir DIR: minden fájl (config, napló, memória) oda kerül.

    Még a config betöltése ELŐTT kell, ezért az argv-ből előre kivesszük."""
    out: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--config-dir" and i + 1 < len(argv):
            target = os.path.abspath(os.path.expanduser(argv[i + 1]))
            os.environ["NINSABA_CONFIG_DIR"] = target
            os.environ["NINSABA_DATA_DIR"] = target
            i += 2
            continue
        if a.startswith("--config-dir="):
            target = os.path.abspath(os.path.expanduser(a.split("=", 1)[1]))
            os.environ["NINSABA_CONFIG_DIR"] = target
            os.environ["NINSABA_DATA_DIR"] = target
            i += 1
            continue
        out.append(a)
        i += 1
    return out


def _utf8_streams() -> None:
    """A kimenet UTF-8 legyen (C/POSIX locale alatt se dobjon UnicodeEncodeError)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def main(argv: list[str] | None = None) -> int:
    _utf8_streams()
    argv = _apply_config_dir(list(sys.argv[1:] if argv is None else argv))
    # A nyelvet előbb állítjuk, hogy a --help is a beállított nyelven szóljon.
    cfg = cfgmod.load_config()
    i18n.set_lang(cfgmod.resolve_lang(cfg))

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.version:
        print(f"ninsaba {__version__}")
        return 0

    if args.init:
        return cmd_init(args)

    # Első indítás: wizard; utána RÖGTÖN folytatjuk (nem kell újraindítani).
    if not cfgmod.config_file().exists():
        if args.list:
            return cmd_list(args)
        if not is_interactive():
            _eprint(i18n.t("config.first_run_noninteractive", file=str(cfgmod.config_file())))
            return 2
        try:
            run_wizard(init=False)
        except WizardAborted as e:
            _eprint(f"[!] {e}")
            return 1
        cfg = cfgmod.load_config()
        if not cfg.get("base_url") and not cfg.get("model"):
            print(i18n.t("wizard.run_again"))
            return 0

    if args.list:
        return cmd_list(args)

    # "ninsaba sessions" — a munkamenet-parancsközpont
    if args.task and args.task[0] == "sessions":
        if not is_interactive() or len(args.task) > 1:
            return cmd_list(args)
        ui_result = run_sessions_ui()
        if ui_result is None:
            return 0
        action, sid = ui_result
        if action == "open" and sid:
            args.resume = sid
        args.task = []

    if _ensure_permission(cfg) is None:
        return 2
    if not str(cfg.get("base_url") or "").strip():
        _eprint(i18n.t("config.missing_base_url", file=str(cfgmod.config_file())))
        return 2
    if not str(cfg.get("model") or "").strip():
        _eprint(i18n.t("config.missing_model", file=str(cfgmod.config_file())))
        return 2

    api_key = cfgmod.resolve_api_key()
    session_id: str | None = None
    resume_messages: list[dict[str, Any]] | None = None
    if args.resume or args.cont:
        if args.resume:
            found = _find_session(args.resume)
            if not found:
                _eprint(i18n.t("tui.resume_missing", id=args.resume))
                return 2
            session_id = found
        else:
            rows = sessmod.list_sessions()
            if not rows:
                _eprint(i18n.t("tui.sessions_empty"))
                return 2
            session_id = rows[0]["session"]
        loaded = _load_resume(session_id)
        if loaded:
            resume_messages = loaded[1]
        else:
            session_id = None

    cwd = Path.cwd()
    agent = Agent(
        cfg,
        api_key=api_key,
        cwd=cwd,
        session_id=session_id,
        resume_messages=resume_messages,
    )
    console = Console(sys.stdout)
    tui = TUI(agent, cfg, api_key=api_key, console=console)

    if args.task:
        text = " ".join(args.task).strip()
        if not text:
            return 2
        console.line(i18n.t("tui.prompt") + text)
        sessmod.write_pid_record(agent.session_id, cwd=str(cwd), model=str(cfg.get("model") or ""))
        try:
            tui.run_user_text(text)
        finally:
            tui.finish()
            sessmod.remove_pid_record()
        return 0

    if not is_interactive():
        # nem TTY és nincs feladat: olvassuk a stdin-t egyetlen feladatként
        text = sys.stdin.read().strip()
        if not text:
            return 0
        sessmod.write_pid_record(agent.session_id, cwd=str(cwd), model=str(cfg.get("model") or ""))
        try:
            tui.run_user_text(text)
        finally:
            tui.finish()
            sessmod.remove_pid_record()
        return 0

    catch_up_auto_memory(cfg, api_key, console, exclude=agent.session_id)
    sessmod.write_pid_record(agent.session_id, cwd=str(cwd), model=str(cfg.get("model") or ""))
    try:
        tui.run()
    finally:
        sessmod.remove_pid_record()
    return 0
