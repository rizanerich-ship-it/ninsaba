"""Végponttól végpontig: valódi CLI + valódi HTTP (mock SSE szerver a szálon)."""
from __future__ import annotations

import io
import json

import pytest

from ninsaba import cli, config as cfgmod, i18n, session as sessmod
from test_api import MockServer, text_chunk, tool_chunk, sse_behavior


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("NINSABA_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("NINSABA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    monkeypatch.delenv("NINSABA_API_KEY", raising=False)
    i18n.set_lang("en")
    yield tmp_path
    i18n.set_lang("en")


def test_task_mode_end_to_end_with_tool_and_auto_memory(home, monkeypatch, capsys):
    server = MockServer()
    try:
        # 1. kör: tool-hívás (write_file), 2. kör: szöveg, 3. hívás: auto-memória kivonat
        server.behaviors.append(
            sse_behavior(
                [
                    tool_chunk(0, id="c1", name="write_file", args='{"path": "hello.txt", "content": "Szia!"}'),
                    {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
                ]
            )
        )
        server.behaviors.append(
            sse_behavior(
                [
                    text_chunk("Kész, megírtam a fájlt."),
                    {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 20, "completion_tokens": 6}},
                ]
            )
        )
        server.behaviors.append(sse_behavior([text_chunk("- A felhasználó szereti a rövid válaszokat")]))

        work = home / "work"
        work.mkdir()
        cfgmod.ensure_dirs()
        cfgmod.config_file().write_text(
            json.dumps(
                {
                    "base_url": server.url,
                    "model": "mock-1",
                    "permission_mode": "full",
                    "show_token_usage": True,
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.chdir(work)
        rc = cli.main(["Írd meg a hello.txt-t!"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Kész, megírtam a fájlt." in out
        assert "⏺ write_file" in out
        assert "[tokens · round 2" in out
        assert (work / "hello.txt").read_text(encoding="utf-8") == "Szia!"
        # a kérés a mock szerverhez ment, a modell és a kulcs-fejléc nélkül is működik
        assert server.requests[0]["path"] == "/chat/completions"
        assert server.requests[0]["body"]["model"] == "mock-1"
        assert "Authorization" not in server.requests[0]["headers"]
        # auto-memória: a kivonat kérésében a memória-rendszerprompt van, a válasz beíródik
        assert len(server.requests) == 3
        assert "durable memory" in server.requests[2]["body"]["messages"][0]["content"]
        auto = cfgmod.auto_memory_file().read_text(encoding="utf-8")
        assert "A felhasználó szereti a rövid válaszokat" in auto
        # a naplóban ott a user, az asszisztens tool-hívás, a tool-eredmény és a záró szöveg
        rows = sessmod.list_sessions()
        assert rows and rows[0]["turns"] == 1
    finally:
        server.close()


def test_list_and_missing_config_errors(home, capsys):
    assert cli.main(["--list"]) == 0
    assert "No saved sessions" in capsys.readouterr().out
    # nincs config és nem TTY → világos hiba, 2-es kód
    rc = cli.main(["feladat"])
    assert rc == 2
    assert "First run needs a terminal" in capsys.readouterr().err


def test_permission_mode_missing_noninteractive(home, monkeypatch, capsys):
    cfgmod.ensure_dirs()
    cfgmod.config_file().write_text(
        json.dumps({"base_url": "http://127.0.0.1:1", "model": "m"}), encoding="utf-8"
    )
    rc = cli.main(["feladat"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "permission_mode" in err
