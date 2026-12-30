"""Toolok — fájl-műveletek, keresés, bash (folyamatcsoporttal, háttérrel)."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from . import i18n

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file. Prefer relative paths from the working directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path"},
                    "offset": {"type": "integer", "description": "1-based start line (optional)"},
                    "limit": {"type": "integer", "description": "Max number of lines (optional)"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a file with the given content.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "str_replace",
            "description": "Replace exact old_string with new_string in a file (one or all occurrences).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                    "replace_all": {"type": "boolean", "default": False},
                },
                "required": ["path", "old_string", "new_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List files and directories in a path.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Directory path (default .)"}},
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep",
            "description": "Search file contents with a regex.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string", "description": "File or directory (default .)"},
                    "glob": {"type": "string", "description": "Optional glob filter e.g. *.py"},
                    "head_limit": {"type": "integer", "default": 80},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": (
                "Run a shell command in the working directory. For long-running commands "
                "(servers, watchers) set background=true and read the output with bg_out / stop it with bg_kill."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "timeout_sec": {"type": "integer", "description": "Timeout in seconds (optional)"},
                    "background": {
                        "type": "boolean",
                        "default": False,
                        "description": "Start in the background and return a bg id (bg-1, bg-2, ...)",
                    },
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "glob_files",
            "description": "Find files by glob pattern under a directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "e.g. **/*.py"},
                    "path": {"type": "string", "description": "Root directory (default .)"},
                    "head_limit": {"type": "integer", "default": 200},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bg_out",
            "description": "Read the output of a background command started with bash background=true.",
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Background id, e.g. bg-1"},
                    "tail_chars": {"type": "integer", "default": 20000},
                },
                "required": ["id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bg_list",
            "description": "List background commands and whether they are still running.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bg_kill",
            "description": "Stop a background command (kills the whole process group).",
            "parameters": {
                "type": "object",
                "properties": {"id": {"type": "string"}},
                "required": ["id"],
            },
        },
    },
]

# Mutáló toolok — az "ask" kapuban kérdés előzi meg
MUTATING = frozenset({"write_file", "str_replace", "bash", "bg_kill"})

DEFAULT_TOOL_MAX_CHARS = 40_000
DEFAULT_BASH_TIMEOUT_SEC = 120


class ToolContext:
    def __init__(
        self,
        cwd: Path,
        *,
        max_read_bytes: int = 400_000,
        max_output_chars: int = DEFAULT_TOOL_MAX_CHARS,
        bash_timeout_sec: int = DEFAULT_BASH_TIMEOUT_SEC,
        bg_dir: Path | None = None,
    ):
        self.cwd = cwd.resolve()
        self.max_read_bytes = max_read_bytes
        self.max_output_chars = max_output_chars
        self.bash_timeout_sec = bash_timeout_sec
        self.bg_dir = bg_dir
        self._bg: dict[str, dict[str, Any]] = {}
        self._bg_seq = 0
        self._fg_seq = 0

    def resolve(self, path: str) -> Path:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = self.cwd / p
        return p.resolve()

    def clip(self, text: str, max_chars: int | None = None) -> str:
        limit = max_chars or self.max_output_chars
        if len(text) <= limit:
            return text
        half = limit // 2
        return text[:half] + f"\n\n… [{len(text) - limit} chars truncated] …\n\n" + text[-half:]


def _clip(text: str, max_chars: int = DEFAULT_TOOL_MAX_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    half = max_chars // 2
    return text[:half] + f"\n\n… [{len(text) - max_chars} chars truncated] …\n\n" + text[-half:]


# --- fájl toolok -----------------------------------------------------------

def tool_read_file(ctx: ToolContext, path: str, offset: int | None = None, limit: int | None = None) -> str:
    p = ctx.resolve(path)
    if not p.is_file():
        return f"ERROR: not a file: {p}"
    try:
        data = p.read_bytes()
    except OSError as e:
        return f"ERROR: {e}"
    if len(data) > ctx.max_read_bytes:
        return f"ERROR: file too large ({len(data)} bytes > {ctx.max_read_bytes}). Use offset/limit or bash head/tail."
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return f"ERROR: binary or non-utf8 file ({len(data)} bytes): {p}"
    lines = text.splitlines()
    start = 1
    if offset is not None and offset > 0:
        start = offset
    end = len(lines)
    if limit is not None and limit > 0:
        end = min(len(lines), start - 1 + limit)
    chunk = lines[start - 1 : end]
    numbered = [f"{i}|{line}" for i, line in enumerate(chunk, start=start)]
    header = f"# {p}  lines {start}-{start + len(chunk) - 1} of {len(lines)}\n" if chunk else f"# {p}  (empty)\n"
    return ctx.clip(header + "\n".join(numbered))


def tool_write_file(ctx: ToolContext, path: str, content: str) -> str:
    p = ctx.resolve(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    except OSError as e:
        return f"ERROR: {e}"
    return f"OK wrote {p} ({len(content)} chars, {content.count(chr(10)) + 1} lines)"


def tool_str_replace(
    ctx: ToolContext, path: str, old_string: str, new_string: str, replace_all: bool = False
) -> str:
    p = ctx.resolve(path)
    if not p.is_file():
        return f"ERROR: not a file: {p}"
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        return f"ERROR: {e}"
    count = text.count(old_string)
    if count == 0:
        return "ERROR: old_string not found"
    if count > 1 and not replace_all:
        return f"ERROR: old_string found {count} times; set replace_all=true or make old_string unique"
    new_text = text.replace(old_string, new_string) if replace_all else text.replace(old_string, new_string, 1)
    n = count if replace_all else 1
    try:
        p.write_text(new_text, encoding="utf-8")
    except OSError as e:
        return f"ERROR: {e}"
    return f"OK replaced {n} occurrence(s) in {p}"


def tool_list_dir(ctx: ToolContext, path: str = ".") -> str:
    p = ctx.resolve(path)
    if not p.is_dir():
        return f"ERROR: not a directory: {p}"
    try:
        entries = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
    except OSError as e:
        return f"ERROR: {e}"
    lines = []
    for e in entries[:500]:
        kind = "dir " if e.is_dir() else "file"
        try:
            size = e.stat().st_size if e.is_file() else 0
        except OSError:
            size = 0
        lines.append(f"{kind}\t{size}\t{e.name}")
    if len(entries) > 500:
        lines.append(f"… ({len(entries) - 500} more)")
    return "\n".join(lines) if lines else "(empty)"


def tool_grep(
    ctx: ToolContext, pattern: str, path: str = ".", glob: str | None = None, head_limit: int = 80
) -> str:
    root = ctx.resolve(path)
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return f"ERROR: bad regex: {e}"
    matches: list[str] = []
    if root.is_file():
        paths = [root]
    elif root.is_dir():
        paths = []
        from fnmatch import fnmatch
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in {".git", "node_modules", "__pycache__", ".venv", "venv"}]
            for name in filenames:
                if glob and not fnmatch(name, glob.replace("**/", "")):
                    continue
                paths.append(Path(dirpath) / name)
                if len(paths) > 5000:
                    break
    else:
        return f"ERROR: path not found: {root}"
    for fp in paths:
        try:
            if fp.stat().st_size > 2_000_000:
                continue
            text = fp.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                matches.append(f"{fp}:{i}:{line}")
                if len(matches) >= head_limit:
                    return ctx.clip("\n".join(matches) + f"\n… truncated to {head_limit}")
    return ctx.clip("\n".join(matches)) if matches else "(no matches)"


def tool_glob_files(ctx: ToolContext, pattern: str, path: str = ".", head_limit: int = 200) -> str:
    root = ctx.resolve(path)
    if not root.exists():
        return f"ERROR: path not found: {root}"
    if root.is_file():
        return str(root)
    matches: list[str] = []
    try:
        if pattern.startswith("/"):
            return "ERROR: use relative pattern under path"
        for p in sorted(root.glob(pattern)):
            if p.is_file():
                try:
                    matches.append(str(p.relative_to(ctx.cwd)))
                except ValueError:
                    matches.append(str(p))
            if len(matches) >= head_limit:
                break
        if not matches and "**" not in pattern:
            for p in sorted(root.rglob(pattern)):
                if p.is_file():
                    try:
                        matches.append(str(p.relative_to(ctx.cwd)))
                    except ValueError:
                        matches.append(str(p))
                if len(matches) >= head_limit:
                    break
    except OSError as e:
        return f"ERROR: {e}"
    return "\n".join(matches) if matches else "(no files)"


# --- bash: folyamatcsoport, háttér -----------------------------------------

def _kill_group(proc: subprocess.Popen) -> None:
    """A teljes folyamatcsoport leállítása (a gyerekek is)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def _bg_slot(ctx: ToolContext, bg_id: str) -> dict[str, Any] | None:
    return ctx._bg.get(str(bg_id).strip())


def _bg_dir(ctx: ToolContext) -> Path:
    return ctx.bg_dir or (ctx.cwd / ".ninsaba-bg")


def _group_alive(pgid: int) -> bool:
    """Él-e a folyamatcsoport (a shell kilépése után is, ha gyerekek maradtak)?"""
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _slot_alive(slot: dict[str, Any]) -> bool:
    proc: subprocess.Popen = slot["proc"]
    return proc.poll() is None or _group_alive(slot["pgid"])


def _register_background(ctx: ToolContext, proc: subprocess.Popen, log_path: Path, command: str) -> str:
    ctx._bg_seq += 1
    bg_id = f"bg-{ctx._bg_seq}"
    ctx._bg[bg_id] = {
        "proc": proc,
        "pgid": proc.pid,
        "log": log_path,
        "command": command,
        "started": time.time(),
    }
    return bg_id


def tool_bash(
    ctx: ToolContext,
    command: str,
    timeout_sec: int | None = None,
    background: bool = False,
) -> str:
    timeout = int(timeout_sec) if timeout_sec else ctx.bash_timeout_sec
    timeout = max(1, min(timeout, ctx.bash_timeout_sec))  # a modell nem emelheti a felső korlát fölé
    env = os.environ.copy()
    if background:
        return _start_background(ctx, command, env)

    bg_dir = _bg_dir(ctx)
    try:
        bg_dir.mkdir(parents=True, exist_ok=True)
        ctx._fg_seq += 1
        log_path = bg_dir / f"fg-{os.getpid()}-{ctx._fg_seq}.log"
        with open(log_path, "wb") as logf:
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=str(ctx.cwd),
                stdin=subprocess.DEVNULL,
                stdout=logf,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,  # saját folyamatcsoport → killpg az egészet leállítja
            )
    except OSError as e:
        return f"ERROR: {e}"

    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_group(proc)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    except KeyboardInterrupt:
        _kill_group(proc)
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        raise

    try:
        text = log_path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        text = ""
    group_alive = _group_alive(proc.pid)

    if timed_out:
        _unlink_quiet(log_path)
        note = f"ERROR: timeout after {timeout}s (process group killed)"
        partial = ("--- partial output ---\n" + text) if text else ""
        return ctx.clip("\n".join(x for x in (note, partial) if x))

    if group_alive:
        # A shell kilépett, de háttér-gyerek(ek) még élnek → a parancs a háttérben
        # folytatódik; a kört NEM fogja (nem várunk a csőre).
        bg_id = _register_background(ctx, proc, log_path, command)
        out = [f"exit_code={proc.returncode}"]
        if text:
            out.append("--- output so far ---\n" + text)
        out.append(
            f"NOTE: the command returned, but its background process group ({proc.pid}) is still running "
            f"as {bg_id}. Read output: bg_out id={bg_id}; stop it: bg_kill id={bg_id}."
        )
        return ctx.clip("\n".join(out))

    _unlink_quiet(log_path)
    return ctx.clip(f"exit_code={proc.returncode}" + (("\n" + text) if text else ""))


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _start_background(ctx: ToolContext, command: str, env: dict[str, str]) -> str:
    bg_dir = _bg_dir(ctx)
    try:
        bg_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return f"ERROR: cannot create background dir: {e}"
    ctx._bg_seq += 1
    num = ctx._bg_seq
    log_path = bg_dir / f"bg-{num}.log"
    try:
        with open(log_path, "wb") as logf:
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=str(ctx.cwd),
                stdin=subprocess.DEVNULL,
                stdout=logf,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,
            )
    except OSError as e:
        return f"ERROR: {e}"
    ctx._bg[f"bg-{num}"] = {
        "proc": proc,
        "pgid": proc.pid,
        "log": log_path,
        "command": command,
        "started": time.time(),
    }
    return f"OK started bg-{num} (pid {proc.pid}) in the background. Read output: bg_out id=bg-{num}; stop: bg_kill id=bg-{num}."


def tool_bg_out(ctx: ToolContext, id: str, tail_chars: int | None = None) -> str:
    slot = _bg_slot(ctx, id)
    if not slot:
        return f"ERROR: unknown background id: {id}"
    limit = int(tail_chars) if tail_chars else 20_000
    limit = max(100, min(limit, ctx.max_output_chars))
    proc: subprocess.Popen = slot["proc"]
    rc = proc.poll()
    try:
        data = Path(slot["log"]).read_bytes()
    except OSError as e:
        return f"ERROR: {e}"
    text = data.decode("utf-8", errors="replace")
    if len(text) > limit:
        text = i18n.t("tools.output_truncated", n=len(text) - limit) + text[-limit:]
    if _slot_alive(slot):
        state = f"running (pid {proc.pid})"
    else:
        state = f"exited with code {rc}"
    return ctx.clip(f"[{id}] {state}\n{text}")


def tool_bg_list(ctx: ToolContext) -> str:
    if not ctx._bg:
        return "(no background commands)"
    lines = []
    for bg_id, slot in ctx._bg.items():
        proc: subprocess.Popen = slot["proc"]
        state = f"running (pid {slot['pgid']})" if _slot_alive(slot) else f"exited ({proc.poll()})"
        lines.append(f"{bg_id}\t{state}\t{slot['command'][:100]}")
    return "\n".join(lines)


def tool_bg_kill(ctx: ToolContext, id: str) -> str:
    slot = _bg_slot(ctx, id)
    if not slot:
        return f"ERROR: unknown background id: {id}"
    proc: subprocess.Popen = slot["proc"]
    if _slot_alive(slot):
        try:
            os.killpg(slot["pgid"], signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return f"OK killed {id} (process group)"
    return f"{id} already exited with code {proc.returncode}"


HANDLERS: dict[str, Callable[..., str]] = {
    "read_file": tool_read_file,
    "write_file": tool_write_file,
    "str_replace": tool_str_replace,
    "list_dir": tool_list_dir,
    "grep": tool_grep,
    "bash": tool_bash,
    "glob_files": tool_glob_files,
    "bg_out": tool_bg_out,
    "bg_list": tool_bg_list,
    "bg_kill": tool_bg_kill,
}


def run_tool(ctx: ToolContext, name: str, arguments: dict[str, Any]) -> str:
    handler = HANDLERS.get(name)
    if not handler:
        return f"ERROR: unknown tool {name!r}"
    try:
        return handler(ctx, **arguments)
    except TypeError as e:
        return f"ERROR: bad arguments for {name}: {e}"
    except Exception as e:  # noqa: BLE001 — surface to model
        return f"ERROR: {type(e).__name__}: {e}"


def parse_tool_args(raw: str | dict[str, Any] | None) -> dict[str, Any]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {"_raw": raw}
