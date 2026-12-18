"""Valódi PTY-s próba: terminálban futó ninsaba (banner, több soros beillesztés, Ctrl+C, kilépés)."""
from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

import pytest

from test_api import MockServer, sse_behavior, text_chunk


def _read_until(fd: int, needle: str, timeout: float = 8.0) -> str:
    buf = ""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r, _, _ = select.select([fd], [], [], 0.1)
        if not r:
            continue
        try:
            data = os.read(fd, 4096)
        except OSError:
            break
        if not data:
            break
        buf += data.decode("utf-8", errors="replace")
        if needle in buf:
            return buf
    raise AssertionError(f"nem érkezett meg: {needle!r}; eddig: {buf[-800:]!r}")


@pytest.fixture()
def pty_env(tmp_path):
    cfgdir = tmp_path / "cfg"
    datadir = tmp_path / "data"
    work = tmp_path / "work"
    work.mkdir()
    return cfgdir, datadir, work


def _spawn(cfgdir: Path, datadir: Path, work: Path, server_url: str):
    cfgdir.mkdir(parents=True, exist_ok=True)
    (cfgdir / "config.json").write_text(
        json.dumps(
            {
                "base_url": server_url,
                "model": "mock-pty",
                "permission_mode": "full",
                "show_token_usage": False,
                "auto_memory": False,
                "lang": "en",
            }
        ),
        encoding="utf-8",
    )
    master, slave = pty.openpty()
    env = dict(os.environ)
    env.update(
        {
            "NINSABA_CONFIG_DIR": str(cfgdir),
            "NINSABA_DATA_DIR": str(datadir),
            "TERM": "xterm-256color",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "LC_MESSAGES": "C.UTF-8",
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "COLUMNS": "100",
            "LINES": "30",
            "PYTHONPATH": str(Path(__file__).resolve().parent.parent),
        }
    )
    env.pop("NO_COLOR", None)
    def _own_tty() -> None:
        # saját munkamenet + ez a pty lesz a vezérlő terminál → a ^C tényleg SIGINT a gyereknek
        os.setsid()
        fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen(
        [sys.executable, "-m", "ninsaba"],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        cwd=str(work),
        env=env,
        close_fds=True,
        preexec_fn=_own_tty,
    )
    os.close(slave)
    return proc, master


def _cleanup(proc, master):
    try:
        os.close(master)
    except OSError:
        pass
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_pty_banner_paste_enter_exit(pty_env):
    cfgdir, datadir, work = pty_env
    server = MockServer()
    proc = master = None
    try:
        server.behaviors.append(sse_behavior([text_chunk("PTY válasz")]))
        proc, master = _spawn(cfgdir, datadir, work, server.url)
        out = _read_until(master, "❯", timeout=15)
        assert "Ninsaba" in out and "mock-pty" in out
        plain = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", out)
        assert any(
            ln.strip().startswith("gate") and ln.strip().endswith("full") for ln in plain.splitlines()
        )
        # több soros beillesztés (bracketed paste), majd Enter = küldés
        os.write(master, b"\x1b[200~elso sor\nmasodik sor\x1b[201~")
        time.sleep(0.3)
        os.write(master, b"\r")
        out2 = _read_until(master, "PTY válasz", timeout=10)
        req = server.requests[0]
        user_msgs = [m for m in req["body"]["messages"] if m["role"] == "user"]
        assert user_msgs[-1]["content"] == "elso sor\nmasodik sor"
        _read_until(master, "❯", timeout=5)
        os.write(master, b"/exit\r")
        assert proc.wait(timeout=8) == 0
    finally:
        if proc is not None:
            _cleanup(proc, master)
        server.close()


def test_pty_ctrl_c_interrupts_stream_and_keeps_partial(pty_env):
    cfgdir, datadir, work = pty_env
    server = MockServer()
    proc = master = None
    try:
        release = threading.Event()

        def slow(h):
            h.send_response(200)
            h.send_header("Content-Type", "text/event-stream")
            h.send_header("Connection", "close")
            h.end_headers()
            h.close_connection = True
            h.wfile.write(("data: " + json.dumps(text_chunk("rész szöveg")) + "\n\n").encode())
            h.wfile.flush()
            release.wait(15)  # a modell még „gondolkodik” — itt jön a Ctrl+C (determinisztikus ablak)

        server.behaviors.append(slow)
        proc, master = _spawn(cfgdir, datadir, work, server.url)
        _read_until(master, "❯", timeout=15)
        os.write(master, b"szia\r")
        _read_until(master, "rész szöveg", timeout=15)
        os.write(master, b"\x03")  # Ctrl+C
        try:
            out = _read_until(master, "interrupted", timeout=15)
        finally:
            release.set()
        assert "interrupted" in out
        _read_until(master, "❯", timeout=10)
        os.write(master, b"/exit\r")
        assert proc.wait(timeout=8) == 0
        # a rész megmaradt a naplóban
        from ninsaba import session as sessmod

        os.environ["NINSABA_DATA_DIR"] = str(datadir)
        rows = list((datadir / "sessions").glob("*.jsonl"))
        assert rows
        text = rows[0].read_text(encoding="utf-8")
        assert "rész szöveg" in text
    finally:
        if proc is not None:
            _cleanup(proc, master)
        server.close()
