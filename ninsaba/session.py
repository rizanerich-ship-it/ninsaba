"""Munkamenet-napló (JSONL), lista, kuka (a saját trash mappába)."""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config as cfgmod

JOURNAL_ROLES = ("user", "assistant", "tool")


def new_session_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def journal_path(session_id: str) -> Path:
    return cfgmod.sessions_dir() / f"{session_id}.jsonl"


def write_meta(session_id: str, *, cwd: str, model: str, name: str = "", base_url: str = "") -> None:
    """A napló első sora: meta (munkakönyvtár, modell, idő)."""
    cfgmod.sessions_dir().mkdir(parents=True, exist_ok=True)
    line = json.dumps(
        {
            "type": "meta",
            "v": 1,
            "session": session_id,
            "ts": time.time(),
            "cwd": cwd,
            "model": model,
            "name": name,
            "base_url": base_url,
        },
        ensure_ascii=False,
    )
    path = journal_path(session_id)
    if not path.exists():
        try:
            path.write_text(line + "\n", encoding="utf-8")
        except OSError:
            pass


def append_message(session_id: str, msg: dict[str, Any], turn: int) -> None:
    """Egy üzenet hozzáfűzése a naplóhoz (a hívó vezeti, meddig írt)."""
    cfgmod.sessions_dir().mkdir(parents=True, exist_ok=True)
    line = json.dumps(
        {"v": 1, "ts": time.time(), "session": session_id, "turn": turn, "msg": msg}, ensure_ascii=False
    )
    try:
        with journal_path(session_id).open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def rewrite_messages(session_id: str, messages: list[dict[str, Any]], *, turn: int = 0) -> None:
    """A napló újraírása a jelenlegi (tömörített) előzménnyel — meta sor megmarad."""
    cfgmod.sessions_dir().mkdir(parents=True, exist_ok=True)
    path = journal_path(session_id)
    meta_line = None
    if path.is_file():
        try:
            first = path.read_text(encoding="utf-8").splitlines()[0]
            if json.loads(first).get("type") == "meta":
                meta_line = first
        except (OSError, IndexError, ValueError):
            meta_line = None
    lines = []
    if meta_line:
        lines.append(meta_line)
    for msg in messages:
        lines.append(
            json.dumps({"v": 1, "ts": time.time(), "session": session_id, "turn": turn, "msg": msg}, ensure_ascii=False)
        )
    tmp = path.with_suffix(".jsonl.tmp")
    try:
        tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def append_usage(session_id: str, usage: Any, round_no: int = 0) -> None:
    """Egy API-kör token-adata a naplóba (a lista részleteihez, 0 API-hívás)."""
    if not isinstance(usage, dict):
        return
    cfgmod.sessions_dir().mkdir(parents=True, exist_ok=True)
    line = json.dumps(
        {"v": 1, "ts": time.time(), "session": session_id, "type": "usage", "round": round_no, "usage": usage},
        ensure_ascii=False,
    )
    try:
        with journal_path(session_id).open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def session_usage(session_id: str) -> dict[str, int]:
    """A naplóban rögzített token-összeg: prompt, completion, cached, requests."""
    path = journal_path(session_id)
    out = {"prompt": 0, "completion": 0, "cached": 0, "requests": 0}
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in raw.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "usage":
            continue
        u = entry.get("usage") or {}
        try:
            out["prompt"] += int(u.get("prompt_tokens") or 0)
            out["completion"] += int(u.get("completion_tokens") or 0)
            out["cached"] += int(u.get("cached_tokens") or 0)
            out["requests"] += 1
        except (TypeError, ValueError):
            continue
    return out


def _pair_up_tool_calls(messages: list[dict]) -> list[dict]:
    """Egy megszakadt kör eldobása: a válasz nélküli tool-hívás és a hozzá tartozó
    árván maradt tool-válaszok kimaradnak (az API elutasítaná a lyukas előzményt)."""
    all_calls: set = set()
    unfinished: set = set()
    for msg in messages:
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            ids = {c.get("id") for c in msg["tool_calls"] if isinstance(c, dict) and c.get("id")}
            all_calls |= ids
            answered = {m.get("tool_call_id") for m in messages if m.get("role") == "tool"}
            if not ids <= answered:
                unfinished |= ids
    out = []
    for m in messages:
        if m.get("role") == "tool":
            cid = m.get("tool_call_id")
            if cid in unfinished or cid not in all_calls:
                continue  # árva tool-válasz (nincs hozzá hívás)
        if m.get("role") == "assistant" and m.get("tool_calls"):
            ids = {c.get("id") for c in m["tool_calls"] if isinstance(c, dict) and c.get("id")}
            if ids & unfinished:
                continue
        out.append(m)
    return out


def read_journal(session_id: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """(meta, üzenetek) egy naplóból."""
    path = journal_path(session_id)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None, []
    meta: dict[str, Any] | None = None
    messages: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # félbeírt sor kimarad, nem végzetes
        if not isinstance(entry, dict):
            continue
        if entry.get("type") == "meta":
            meta = entry
            continue
        msg = entry.get("msg")
        if isinstance(msg, dict) and msg.get("role") in JOURNAL_ROLES:
            messages.append(msg)
    return meta, _pair_up_tool_calls(messages)


def load_messages(session_id: str) -> list[dict[str, Any]]:
    return read_journal(session_id)[1]


def turns_in(session_id: str) -> int:
    """Hány user-kör volt a naplóban."""
    _, messages = read_journal(session_id)
    return sum(1 for m in messages if m.get("role") == "user")


def pid_record_file(pid: int | None = None) -> Path:
    return cfgmod.sessions_dir() / f"{pid if pid is not None else os.getpid()}.json"


def write_pid_record(session_id: str, *, cwd: str = "", model: str = "") -> Path | None:
    """A futó folyamat magáról: <pid>.json (a munkamenet-parancsközpont olvassa)."""
    try:
        cfgmod.sessions_dir().mkdir(parents=True, exist_ok=True)
        path = pid_record_file()
        path.write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "session": session_id,
                    "cwd": cwd,
                    "model": model,
                    "started": time.time(),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return path
    except OSError:
        return None


def remove_pid_record() -> None:
    try:
        pid_record_file().unlink()
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def running_sessions() -> dict[str, int]:
    """session_id → pid: a most futó munkamenetek (élő pid). A holt pid fájlját töröljük."""
    d = cfgmod.sessions_dir()
    out: dict[str, int] = {}
    if not d.is_dir():
        return out
    for path in d.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            pid = int(data.get("pid"))
            sid = str(data.get("session") or "")
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if not _pid_alive(pid):
            try:
                path.unlink()
            except OSError:
                pass
            continue
        if sid:
            out[sid] = pid
    return out


def rename_session(session_id: str, title: str) -> bool:
    """A munkamenet átnevezése: új meta-sor a napló végére (a legutolsó meta nyer)."""
    path = journal_path(session_id)
    if not path.is_file():
        return False
    meta, _ = read_journal(session_id)
    new_meta = dict(meta or {"type": "meta", "v": 1, "session": session_id, "ts": time.time()})
    new_meta["title"] = title.strip()[:120]
    try:
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(new_meta, ensure_ascii=False) + "\n")
        return True
    except OSError:
        return False


def list_sessions() -> list[dict[str, Any]]:
    """Minden napló, legfrissebb elöl (cím + fut állapot)."""
    d = cfgmod.sessions_dir()
    out: list[dict[str, Any]] = []
    if not d.is_dir():
        return out
    running = running_sessions()
    for path in d.glob("*.jsonl"):
        try:
            stat = path.stat()
        except OSError:
            continue
        meta, messages = read_journal(path.stem)
        first_user = next((m.get("content") for m in messages if m.get("role") == "user"), "")
        out.append(
            {
                "session": path.stem,
                "mtime": stat.st_mtime,
                "bytes": stat.st_size,
                "messages": len(messages),
                "turns": sum(1 for m in messages if m.get("role") == "user"),
                "cwd": (meta or {}).get("cwd", ""),
                "model": (meta or {}).get("model", ""),
                "title": (meta or {}).get("title", ""),
                "preview": str(first_user or "").replace("\n", " ")[:70],
                "running": path.stem in running,
                "pid": running.get(path.stem),
            }
        )
    out.sort(key=lambda r: r["mtime"], reverse=True)
    return out


# --- saját kuka: ~/.local/share/ninsaba/trash/ -----------------------------

def trash_session(session_id: str) -> Path | None:
    """A munkamenet a saját kukába kerül (os.rename/shutil.move, visszaállítható)."""
    src = journal_path(session_id)
    if not src.is_file():
        return None
    tdir = cfgmod.trash_dir()
    tdir.mkdir(parents=True, exist_ok=True)
    # A bélyeg mikroszekundummal pontos (kötőjel nélkül, hogy a restore_session
    # "-" menti szétbontása ne változzon): két gyors kukázás sorrendje így is
    # egyértelmű, nem a munkamenet-azonosító ábécéje dönt.
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S%f")
    dst = tdir / f"{stamp}-{session_id}.jsonl"
    n = 1
    while dst.exists():
        dst = tdir / f"{stamp}-{session_id}-{n}.jsonl"
        n += 1
    try:
        shutil.move(str(src), str(dst))
        return dst
    except OSError:
        return None


def _trash_stamp(name: str) -> str:
    """A kukafájlnév időbélyege ("YYYYMMDD-HHMMSS[ffffff]") egybefűzve.

    A régi nevek másodperc-pontosak (6 jegy), az újak mikroszekundumosak (12):
    a hosszabb, azonos előtagú bélyeg nagyobbnak számít, tehát a későbbi elöl.
    """
    parts = name.split("-", 2)
    if len(parts) >= 2:
        return parts[0] + parts[1]
    return parts[0]


def list_trash() -> list[Path]:
    """A kuka fájljai, a LEGUTÓBB KUKÁZOTT elöl.

    A név a kukázás idejével kezdődik ("YYYYMMDD-HHMMSSffffff-<id>.jsonl"), ezért
    a bélyeg szerint csökkenő a sorrend — az mtime nem jó: áthelyezéskor a régi
    fájl módosítási ideje megmarad. Azonos bélyegnél (ütközés) a "-N" toldalék a
    későbbi (hosszabb név), ezért a hossz is a kulcs része.
    """
    tdir = cfgmod.trash_dir()
    if not tdir.is_dir():
        return []
    files = [p for p in tdir.glob("*.jsonl") if p.is_file()]
    files.sort(key=lambda p: (_trash_stamp(p.name), len(p.name), p.name), reverse=True)
    return files


def restore_session(trash_name: str) -> str | None:
    """Visszaállítás a kukából a sessions mappába. Visszaadja a session id-t."""
    tdir = cfgmod.trash_dir()
    name = Path(trash_name).name
    if not name.endswith(".jsonl"):
        name += ".jsonl"
    src = tdir / name
    if not src.is_file():
        return None
    # "20261218-210000-<id>.jsonl" → "<id>"; ha ütközés lenne, időbélyeggel új név
    stem = src.stem
    parts = stem.split("-", 2)
    session_id = parts[2] if len(parts) == 3 and parts[2] else stem
    cfgmod.sessions_dir().mkdir(parents=True, exist_ok=True)
    dst = journal_path(session_id)
    if dst.exists():
        session_id = f"{session_id}-restored-{uuid.uuid4().hex[:4]}"
        dst = journal_path(session_id)
    try:
        shutil.move(str(src), str(dst))
        return session_id
    except OSError:
        return None
