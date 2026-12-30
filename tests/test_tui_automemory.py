"""4. mérföldkő: TUI (kimenet, engedély-kapu, parancsok) + önműködő memória-kivonat."""
from __future__ import annotations

import io
import json
import os
import re

import pytest

from ninsaba import api, automemory, config as cfgmod, i18n, session as sessmod
from ninsaba.agent import Agent
from ninsaba.tui import Console, TUI


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("NINSABA_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("NINSABA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    i18n.set_lang("en")
    yield tmp_path
    i18n.set_lang("en")


def make_cfg(**over):
    cfg = cfgmod.load_config()
    cfg.update(
        {
            "base_url": "http://127.0.0.1:1",
            "model": "m1",
            "permission_mode": "full",
            "show_token_usage": False,
        }
    )
    cfg.update(over)
    return cfg


def text_reply(text):
    return api.ChatResult(text=text)


def emitting(text):
    """Olyan fake fő-hívás, ami a szöveget az on_text-en is kiküldi (mint az igazi stream)."""
    def f(kw):
        if kw.get("on_text"):
            kw["on_text"](text)
        return api.ChatResult(text=text)
    return f


def tool_reply(*calls):
    tcs = [
        {"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
        for i, (n, a) in enumerate(calls)
    ]
    return api.ChatResult(text="", tool_calls=tcs, finish_reason="tool_calls")


class Disp:
    """A hívás típusa szerint válaszoló fake stream (fő hívás vs. kivonat/összefoglaló)."""

    def __init__(self, main_fn, extract_fn=None):
        self.main_fn = main_fn
        self.extract_fn = extract_fn
        self.calls = []

    def __call__(self, **kw):
        self.calls.append(kw)
        system = kw["messages"][0]["content"]
        if "durable memory" in system:
            assert self.extract_fn is not None
            return api.ChatResult(text=self.extract_fn(kw))
        return self.main_fn(kw)


def make_tui(home, tmp_path, fake, *, cfg=None, console=None, **kw):
    cfg = cfg or make_cfg()
    console = console or Console(io.StringIO())
    agent = Agent(cfg, cwd=tmp_path, stream_fn=fake)
    tui = TUI(agent, cfg, api_key="", console=console, **kw)
    return tui, agent, console


# --- TUI: kimenet ----------------------------------------------------------

def test_tui_streams_text_and_tool_lines(home, tmp_path):
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    replies = [tool_reply(("read_file", {"path": "a.txt"})), emitting("Kész a válasz.")]

    def main_fn(kw):
        r = replies.pop(0)
        return r(kw) if callable(r) else r

    fake = Disp(main_fn)
    tui, agent, console = make_tui(home, tmp_path, fake)
    tui.run_user_text("olvasd")
    out = console.out.getvalue()
    assert "⏺ read_file" in out and "a.txt" in out
    assert "hello" in out  # a tool-eredmény rövid összegzése
    assert "Kész a válasz." in out


def test_tui_api_error_is_localized_and_does_not_crash(home, tmp_path):
    def boom(kw):
        raise api.APIError("API HTTP 402: no credit", status=402)

    tui, agent, console = make_tui(home, tmp_path, Disp(boom), extract_stream_fn=lambda **kw: api.ChatResult(text=""))
    tui.run_user_text("szia")
    out = console.out.getvalue()
    assert "402" in out and "payment" in out.lower()
    # a következő üzenet továbbra is mehet
    tui2, _, console2 = make_tui(home, tmp_path, Disp(emitting("ok")), extract_stream_fn=lambda **kw: api.ChatResult(text=""))
    tui2.run_user_text("újra")
    assert "ok" in console2.out.getvalue()


def test_tui_approval_deny_then_m_saves_always(home, tmp_path):
    cfg = make_cfg(permission_mode="ask")
    answers = iter(["n"])

    def fake_main(kw):
        if not any(m.get("role") == "tool" for m in kw["messages"]):
            return tool_reply(("write_file", {"path": "x.txt", "content": "nem"}))
        return text_reply("vége")

    tui, agent, console = make_tui(
        home, tmp_path, Disp(fake_main), cfg=cfg, ask_fn=lambda p="": next(answers),
        extract_stream_fn=lambda **kw: api.ChatResult(text=""),
    )
    tui.run_user_text("írj")
    assert "Permission needed: write_file" in console.out.getvalue()
    assert not (tmp_path / "x.txt").exists()

    # 'm' = mindig (elmentve a configba)
    answers2 = iter(["m"])
    replies = [tool_reply(("write_file", {"path": "y.txt", "content": "igen"})), text_reply("kész")]

    def fake_main2(kw):
        return replies.pop(0)

    tui2, agent2, console2 = make_tui(
        home, tmp_path, Disp(fake_main2), cfg=make_cfg(permission_mode="ask"),
        ask_fn=lambda p="": next(answers2),
        extract_stream_fn=lambda **kw: api.ChatResult(text=""),
    )
    tui2.run_user_text("írj")
    assert (tmp_path / "y.txt").read_text() == "igen"
    assert "Permission needed: write_file" in console2.out.getvalue()
    saved = json.loads(cfgmod.config_file().read_text(encoding="utf-8"))
    assert "write_file" in saved["always_allow_tools"]


def test_tui_retry_and_partial_notice(home, tmp_path):
    def fake_main(kw):
        on_retry = kw["on_retry"]
        on_text = kw["on_text"]
        on_text("rész")
        on_retry(2, 5, 2.0, True)
        on_text(" kész")
        return text_reply("rész kész")

    tui, agent, console = make_tui(home, tmp_path, Disp(fake_main))
    tui.run_user_text("szia")
    out = console.out.getvalue()
    assert "↻ retrying (2/5, after the interrupted part)" in out
    assert "rész" in out and "kész" in out


def test_tui_commands_and_loop(home, tmp_path):
    lines = iter(["hello", "/model gpt-4o", "/model", "/help", "/sessions", "/exit"])
    cfg = make_cfg()
    fake = Disp(emitting("válasz"))
    tui, agent, console = make_tui(
        home, tmp_path, fake, cfg=cfg, read_input=lambda: next(lines),
        extract_stream_fn=lambda **kw: api.ChatResult(text=""),
    )
    tui.run()
    out = console.out.getvalue()
    assert "válasz" in out
    assert "Model set: gpt-4o" in out and "Model: gpt-4o" in out
    assert "Commands:" in out
    assert "Sessions:" in out
    assert cfgmod.load_config()["model"] == "gpt-4o"
    assert "Bye. Session:" in out


def test_model_change_mid_session_applies_to_next_request(home, tmp_path):
    # /model a munkamenet KÖZBEN: a következő API-hívás már az új nevet kapja
    # (a TUI és az Agent UGYANAZT a cfg-szótárat használja).
    lines = iter(["/model gpt-4o", "hello", "/exit"])
    cfg = make_cfg()
    fake = Disp(emitting("ok"))
    tui, agent, console = make_tui(
        home, tmp_path, fake, cfg=cfg, read_input=lambda: next(lines),
        extract_stream_fn=lambda **kw: api.ChatResult(text=""),
    )
    tui.run()
    main_calls = [c for c in fake.calls if "durable memory" not in c["messages"][0]["content"]]
    assert main_calls and main_calls[0]["model"] == "gpt-4o"
    assert cfgmod.load_config()["model"] == "gpt-4o"


def test_tui_system_and_memory_commands(home, tmp_path):
    lines = iter(["/system Legyél rövid.", "/system", "/memory", "/compact", "/exit"])
    cfg = make_cfg()
    fake = Disp(emitting("ok"))
    tui, agent, console = make_tui(
        home, tmp_path, fake, cfg=cfg, read_input=lambda: next(lines),
        extract_stream_fn=lambda **kw: api.ChatResult(text=""),
    )
    tui.run()
    out = console.out.getvalue()
    assert "Extra system instructions set." in out
    assert "Legyél rövid." in agent.messages[0]["content"]
    assert "Extra system instructions: Legyél rövid." in out
    assert "Memory file:" in out


# --- önműködő memória-kivonat --------------------------------------------

def test_parse_facts_filters_secrets_and_limits():
    raw = "\n".join(
        [
            "- A felhasználó a Python-t kedveli",
            "- API kulcs: sk-abcdef1234567890",
            "- ghp_ABCDEFGHIJKLMNOPQRST",
            "- A projekt neve Ninsaba",
            "ez nem lista",
            "NONE",
            "- rövid",
            "- " + "x" * 500,
            "- A projekt neve Ninsaba",  # duplikátum
            "- harmadik tény",
            "- negyedik tény",
            "- ötödik tény",
            "- hatodik tény",
        ]
    )
    facts = automemory.parse_facts(raw)
    assert len(facts) == 5
    assert not any("sk-" in f or "ghp_" in f for f in facts)
    assert facts[0] == "A felhasználó a Python-t kedveli"
    assert facts.count("A projekt neve Ninsaba") <= 1


def test_looks_like_secret():
    assert automemory.looks_like_secret("sk-ABCDEF123456")
    assert automemory.looks_like_secret("password=hunter2")
    assert automemory.looks_like_secret("jelszó: titok")
    assert automemory.looks_like_secret("A" * 45)
    assert not automemory.looks_like_secret("a projekt Python-ban van")


def test_extract_pending_writes_auto_memory_and_marks_done(home, tmp_path):
    sid = sessmod.new_session_id()
    sessmod.write_meta(sid, cwd=str(tmp_path), model="m1")
    sessmod.append_message(sid, {"role": "user", "content": "kedvelem a python-t"}, 1)
    sessmod.append_message(sid, {"role": "assistant", "content": "rendben"}, 1)

    calls = []

    def fake_stream(**kw):
        calls.append(kw)
        return api.ChatResult(text="- A felhasználó a Python-t kedveli\n- Titok: sk-1234567890abcdef\n- A projekt: Ninsaba")

    cfg = make_cfg()
    facts = automemory.extract_pending(cfg, "", stream_fn=fake_stream)
    assert len(facts) == 2
    text = cfgmod.auto_memory_file().read_text(encoding="utf-8")
    assert "A felhasználó a Python-t kedveli" in text
    assert "sk-1234567890abcdef" not in text
    assert f"## " in text and sid in text
    assert len(calls) == 1 and calls[0]["messages"][0]["role"] == "system"
    # másodszor: már nincs mit kivonni
    assert automemory.extract_pending(cfg, "", stream_fn=fake_stream) == []
    assert len(calls) == 1


def test_extract_pending_retries_after_api_error(home, tmp_path):
    sid = sessmod.new_session_id()
    sessmod.write_meta(sid, cwd=str(tmp_path), model="m1")
    sessmod.append_message(sid, {"role": "user", "content": "első"}, 1)

    def failing(**kw):
        raise api.APIError("szünet", status=503)

    cfg = make_cfg()
    assert automemory.extract_pending(cfg, "", stream_fn=failing) == []
    # nincs 'done' → a következő indítás újrapróbálja
    ok = lambda **kw: api.ChatResult(text="- Fontos tény a projektről")
    facts = automemory.extract_pending(cfg, "", stream_fn=ok)
    assert facts == ["Fontos tény a projektről"]


def test_finish_runs_extract_on_exit_and_writes_facts(home, tmp_path):
    cfg = make_cfg()
    fake = Disp(
        lambda kw: text_reply("A python-t használjuk."),
        extract_fn=lambda kw: "- A felhasználó a Python-t kedveli",
    )
    # a stream_fn a fő hívás és a kivonat hívás esetén is ugyanaz az objektum
    agent = Agent(cfg, cwd=tmp_path, stream_fn=fake)
    console = Console(io.StringIO())
    tui = TUI(agent, cfg, api_key="", console=console, extract_stream_fn=fake)
    tui.run_user_text("mit használunk?")
    tui.finish()
    out = console.out.getvalue()
    assert "Auto-memory: 1 new fact(s) written" in out
    text = cfgmod.auto_memory_file().read_text(encoding="utf-8")
    assert "A felhasználó a Python-t kedveli" in text
    assert agent.session_id in text


def test_finish_skips_extract_for_empty_session(home, tmp_path):
    cfg = make_cfg()
    calls = []

    def fake(**kw):
        calls.append(kw)
        return api.ChatResult(text="nem kell")

    agent = Agent(cfg, cwd=tmp_path, stream_fn=fake)
    console = Console(io.StringIO())
    tui = TUI(agent, cfg, api_key="", console=console, extract_stream_fn=fake)
    tui.finish()
    assert calls == []
    state = automemory._load_state()
    assert agent.session_id in state["done"]


def test_agent_interrupt_keeps_partial_text(home, tmp_path):
    cfg = make_cfg()

    def fake(**kw):
        kw["on_text"]("megkapott rész")
        raise KeyboardInterrupt()

    agent = Agent(cfg, cwd=tmp_path, stream_fn=fake)
    with pytest.raises(KeyboardInterrupt):
        agent.run_turn("szia")
    assert agent.messages[-1] == {"role": "assistant", "content": "megkapott rész"}
    journal = sessmod.load_messages(agent.session_id)
    assert journal[-1]["content"] == "megkapott rész"


def test_tui_banner_shows_gate_and_more_commands(home, tmp_path):
    cfg = make_cfg(permission_mode="ask")
    (tmp_path / "sub").mkdir()
    lines = iter(
        [
            "/yolo",
            "/ask",
            "/name Sanyi",
            "/base-url http://127.0.0.1:9/v1",
            "/cwd sub",
            "/cwd",
            "első kérdés",
            "/copy",
            "/clear",
            "/exit",
        ]
    )

    def main_fn(kw):
        kw["on_text"]("a válasz szövege")
        return api.ChatResult(text="a válasz szövege")

    copied = []
    import ninsaba.tui as tui_mod

    orig = tui_mod.copy_to_clipboard
    tui_mod.copy_to_clipboard = lambda text, console: (copied.append(text) or True)
    try:
        tui, agent, console = make_tui(
            home, tmp_path, Disp(main_fn), cfg=cfg, read_input=lambda: next(lines),
            extract_stream_fn=lambda **kw: api.ChatResult(text=""),
        )
        tui.run()
    finally:
        tui_mod.copy_to_clipboard = orig
    out = console.out.getvalue()
    assert any(
        ln.strip().startswith("gate") and ln.strip().endswith("ask") for ln in out.splitlines()
    )
    assert "Gate: full" in out and "Gate: ask" in out
    assert "Name set: Sanyi" in out
    assert "API base URL set: http://127.0.0.1:9/v1" in out
    assert f"Working directory changed: {tmp_path / 'sub'}" in out
    assert copied == ["a válasz szövege"]
    assert "Conversation cleared" in out
    assert "the previous journal stays" in out
    assert agent.session_id not in ("", None)
    assert cfgmod.load_config()["permission_mode"] == "ask"
    assert cfgmod.load_config()["name"] == "Sanyi"


def test_tui_tool_result_folding(home, tmp_path):
    (tmp_path / "many.txt").write_text("\n".join(f"sor {i}" for i in range(30)), encoding="utf-8")
    replies = [tool_reply(("read_file", {"path": "many.txt"})), emitting("kész")]
    fake = Disp(lambda kw: replies.pop(0)(kw) if callable(replies[0]) else replies.pop(0))
    tui, agent, console = make_tui(home, tmp_path, fake, extract_stream_fn=lambda **kw: api.ChatResult(text=""))
    tui.run_user_text("olvasd")
    out = console.out.getvalue()
    assert "sor 0" in out
    assert "sor 29" not in out  # a hosszú kimenet összecsukva
    assert "more lines" in out


def test_styler_no_color_and_256_fallback(monkeypatch):
    from ninsaba.themes import Styler, get_theme, scale_hex

    t = get_theme("tokyo-night")
    assert t.hex("blue") == "#7aa2f7"
    assert get_theme("nincs ilyen").name == "tokyo-night"
    s = Styler(t, enabled=True, truecolor=True)
    painted = s.paint("x", "blue")
    assert painted.startswith("\x1b[38;2;122;162;247m") and painted.endswith("\x1b[0m")
    s256 = Styler(t, enabled=True, truecolor=False)
    assert s256.paint("x", "blue").startswith("\x1b[38;5;")
    off = Styler(t, enabled=False)
    assert off.paint("x", "blue") == "x"
    # hex szín közvetlenül (a logó árnyalatához) és sötétítés
    assert s.paint("x", "#644e2e").startswith("\x1b[38;2;100;78;46m")
    assert s256.paint("x", "#644e2e").startswith("\x1b[38;5;")
    assert scale_hex("#e0af68", 1.0) == "#e0af68"
    assert scale_hex("#e0af68", 0.5) == "#705834"


def test_catch_up_excludes_current_session(home, tmp_path, monkeypatch):
    """Élő próbában mért hiba: az induláskori catch-up a MOST indult (0 turnös)
    munkamenetet „no turns” jelöléssel lezárta → a kilépéskori kivonat kimaradt."""
    from ninsaba import tui as tui_mod

    old = sessmod.new_session_id()
    sessmod.write_meta(old, cwd=str(tmp_path), model="m1")
    sessmod.append_message(old, {"role": "user", "content": "régi kérdés"}, 1)
    sessmod.append_message(old, {"role": "assistant", "content": "régi válasz"}, 1)

    cur = sessmod.new_session_id()
    sessmod.write_meta(cur, cwd=str(tmp_path), model="m1")  # az épp induló: 0 turn

    calls = []

    def fake_stream(**kw):
        calls.append(kw)
        return api.ChatResult(text="- Régi tény" if len(calls) == 1 else "- Új tény")

    monkeypatch.setattr(api, "stream_chat", fake_stream)
    cfg = make_cfg()
    console = Console(io.StringIO())
    tui_mod.catch_up_auto_memory(cfg, "", console, exclude=cur)

    state = automemory._load_state()
    assert old in state["done"]
    assert cur not in state["done"]  # a saját munkamenet nyitva marad
    assert len(calls) == 1

    # a saját munkamenet a kilépéskori kivonatnál még feldolgozásra kerül
    sessmod.append_message(cur, {"role": "user", "content": "új kérdés"}, 1)
    sessmod.append_message(cur, {"role": "assistant", "content": "új válasz"}, 1)
    facts = automemory.extract_pending(cfg, "", session_id=cur, stream_fn=fake_stream)
    assert facts == ["Új tény"]
    assert cur in automemory._load_state()["done"]
    text = cfgmod.auto_memory_file().read_text(encoding="utf-8")
    assert "Új tény" in text and cur in text


def test_model_pick_uses_provider_list(home, tmp_path, monkeypatch):
    from ninsaba import tui as tuimod

    cfg = make_cfg()
    tui, agent, console = make_tui(home, tmp_path, Disp(emitting("ok")), cfg=cfg)
    calls = []
    monkeypatch.setattr(api, "list_models", lambda base, key="": calls.append((base, key)) or ["m1", "deepseek-v4-pro"])
    seen = {}
    def fake_choose(cur, models):
        seen["cur"] = cur
        seen["models"] = models
        return "deepseek-v4-pro"
    monkeypatch.setattr(tuimod, "_choose_from_models", fake_choose)
    tui.command("/model")
    assert calls == [("http://127.0.0.1:1", "")]
    assert seen == {"cur": "m1", "models": ["m1", "deepseek-v4-pro"]}
    assert cfg["model"] == "deepseek-v4-pro"
    assert cfgmod.load_config()["model"] == "deepseek-v4-pro"
    assert "Model set: deepseek-v4-pro" in console.out.getvalue()


def test_model_pick_cancel_keeps_current_and_lists_models(home, tmp_path, monkeypatch):
    from ninsaba import tui as tuimod

    cfg = make_cfg()
    tui, agent, console = make_tui(home, tmp_path, Disp(emitting("ok")), cfg=cfg)
    monkeypatch.setattr(api, "list_models", lambda base, key="": ["deepseek-flash", "deepseek-v4-pro"])
    monkeypatch.setattr(tuimod, "_choose_from_models", lambda cur, models: None)
    tui.command("/model")
    out = console.out.getvalue()
    assert cfg["model"] == "m1"
    assert "Available models: deepseek-flash, deepseek-v4-pro" in out
    assert "Model: m1" in out


def test_model_pick_list_unavailable_shows_current(home, tmp_path, monkeypatch):
    cfg = make_cfg()
    tui, agent, console = make_tui(home, tmp_path, Disp(emitting("ok")), cfg=cfg)
    monkeypatch.setattr(api, "list_models", lambda base, key="": [])
    tui.command("/model")
    out = console.out.getvalue()
    assert cfg["model"] == "m1"
    assert "Model: m1" in out
    assert "Available models" not in out


def test_model_pick_same_model_selected(home, tmp_path, monkeypatch):
    from ninsaba import tui as tuimod

    cfg = make_cfg()
    tui, agent, console = make_tui(home, tmp_path, Disp(emitting("ok")), cfg=cfg)
    monkeypatch.setattr(api, "list_models", lambda base, key="": ["m1", "m2"])
    monkeypatch.setattr(tuimod, "_choose_from_models", lambda cur, models: cur)
    tui.command("/model")
    out = console.out.getvalue()
    assert "Model: m1" in out
    assert "Model set" not in out


# --- fejléc (DeepSeek CLI elrendezés) és a munkamenet-központ beszélgetés közben ---

class _TTY(io.StringIO):
    def isatty(self) -> bool:  # noqa: D102
        return True


def test_tui_banner_deepseek_layout(home, tmp_path):
    cfg = make_cfg(model="deepseek-flash", name="Ninsaba")
    tui, agent, console = make_tui(home, tmp_path, Disp(emitting("ok")), cfg=cfg)
    tui.banner()
    raw = console.out.getvalue().splitlines()
    assert raw[-1] == ""  # parancssor után üres sor (mint a DeepSeek CLI-ben)
    lines = [ln for ln in raw if ln.strip()]
    # fejléc = név + verzió + idő, két elválasztó, négy címkézett sor, üdvözlés, parancsok
    assert lines[0].strip().startswith("NINSABA") and "v" in lines[0] and "|" in lines[0]
    assert set(lines[1].strip()) == {"─"}
    labels = [ln.strip().split()[0] for ln in lines[2:6]]
    assert labels == ["model", "cwd", "gate", "session"]
    assert lines[2].strip().endswith("deepseek-flash")
    assert lines[4].strip().endswith("full")
    assert agent.session_id in lines[5]
    assert lines[6].strip() == lines[1].strip()
    assert lines[7].strip().startswith("Hi! I am Ninsaba.")
    assert lines[8].strip().startswith("Commands:")
    assert "⣠" not in console.out.getvalue()  # nem terminálon a logó nem rajzolódik ki


def _wide_terminal(monkeypatch, columns: int) -> None:
    import shutil

    monkeypatch.setattr(shutil, "get_terminal_size", lambda *a, **k: os.terminal_size((columns, 40)))


def test_tui_banner_logo_above_header_on_tty(home, tmp_path, monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("COLORTERM", "truecolor")
    _wide_terminal(monkeypatch, 80)
    cfg = make_cfg(model="deepseek-flash", name="Ninsaba")
    console = Console(_TTY())
    tui, agent, console = make_tui(home, tmp_path, Disp(emitting("ok")), cfg=cfg, console=console)
    tui.banner()
    raw = console.out.getvalue().splitlines()
    # a 17 soros, 44 oszlopos logó + üres sor után jön a fejléc (a név+verzió sor)
    plain = [re.sub(r"\x1b\[[0-9;]*m", "", ln) for ln in raw]
    assert len(raw[:17]) == 17 and all(ln.startswith("  ") for ln in raw[:17])
    assert all(len(ln) == 46 for ln in plain[:17])  # 2 behúzás + 44 oszlop, mind azonos hosszú
    assert plain[0].startswith("  ⠀") and "⣠⣾" in plain[0]
    assert plain[17] == ""
    assert plain[18].strip().startswith("NINSABA")
    # a jel közepe teljes arany (#e0af68), a széle halványabb (4/9 arany)
    logo_ansi = "\n".join(raw[:17])
    assert "\x1b[38;2;224;175;104m" in logo_ansi
    assert "\x1b[38;2;100;78;46m" in logo_ansi
    # a NINSABA felirat is arany (#e0af68)
    assert raw[18].startswith("  \x1b[38;2;224;175;104m")
    # a prompt jele (❯) is arany
    assert tui._prompt_text().startswith("\x1b[38;2;224;175;104m")
    assert "❯" in tui._prompt_text()


def test_tui_banner_logo_skipped_on_narrow_terminal(home, tmp_path, monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    _wide_terminal(monkeypatch, 45)  # 44 oszlop + 2 behúzás = 46 kell
    cfg = make_cfg(model="deepseek-flash", name="Ninsaba")
    tui, agent, console = make_tui(home, tmp_path, Disp(emitting("ok")), cfg=cfg, console=Console(_TTY()))
    tui.banner()
    assert "⣠" not in console.out.getvalue()


def test_tui_banner_logo_plain_under_no_color(home, tmp_path, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    _wide_terminal(monkeypatch, 80)
    cfg = make_cfg(model="deepseek-flash", name="Ninsaba")
    tui, agent, console = make_tui(home, tmp_path, Disp(emitting("ok")), cfg=cfg, console=Console(_TTY()))
    tui.banner()
    out = console.out.getvalue()
    assert "\x1b[" not in out  # NO_COLOR: se szín, se formázás
    assert "⣠⣾" in out.splitlines()[0]


def test_sessions_command_opens_center_when_interactive(home, tmp_path, monkeypatch):
    calls = []
    import ninsaba.sessions_ui as sui

    monkeypatch.setattr(sui, "run_sessions_ui", lambda: calls.append(1) or None)
    console = Console(_TTY())
    tui, agent, _ = make_tui(home, tmp_path, Disp(emitting("ok")), console=console)
    tui.cmd_sessions()
    assert calls == [1]


def test_sessions_command_prints_list_when_not_interactive(home, tmp_path):
    tui, agent, console = make_tui(home, tmp_path, Disp(emitting("ok")), read_input=lambda: "")
    sessmod.append_message(agent.session_id, {"role": "user", "content": "korábbi"}, 0)
    tui.cmd_sessions()
    out = console.out.getvalue()
    assert "Sessions:" in out and agent.session_id in out


def test_sessions_key_opens_center_and_continues(home, tmp_path, monkeypatch):
    from ninsaba.tui import SESSIONS_KEY

    calls = []
    import ninsaba.sessions_ui as sui

    monkeypatch.setattr(sui, "run_sessions_ui", lambda: calls.append(1) or None)
    lines = iter([SESSIONS_KEY, "/exit"])
    tui, agent, console = make_tui(
        home, tmp_path, Disp(emitting("ok")), read_input=lambda: next(lines)
    )
    tui.run()
    assert calls == [1]
    assert "Bye. Session:" in console.out.getvalue()


def test_switch_session_loads_other_journal(home, tmp_path):
    tui, agent, console = make_tui(home, tmp_path, Disp(emitting("ok")))
    old_sid = agent.session_id
    other = sessmod.new_session_id()
    sessmod.append_message(other, {"role": "user", "content": "korábbi kérdés"}, 0)
    sessmod.append_message(other, {"role": "assistant", "content": "korábbi válasz"}, 0)
    tui._switch_session(other)
    assert agent.session_id == other
    contents = [m.get("content") for m in agent.messages]
    assert contents[0] != "korábbi kérdés"  # a system prompt az első
    assert "korábbi kérdés" in contents and "korábbi válasz" in contents
    assert "Session switched" in console.out.getvalue()
    rec = json.loads(sessmod.pid_record_file().read_text(encoding="utf-8"))
    assert rec["session"] == other
    assert old_sid != other


def test_switch_session_missing_is_reported(home, tmp_path):
    tui, agent, console = make_tui(home, tmp_path, Disp(emitting("ok")))
    before = agent.session_id
    tui._switch_session("nincs-ilyen-session")
    assert agent.session_id == before
    assert "Could not load session" in console.out.getvalue()


def test_sessions_center_enter_switches_and_esc_stays(home, tmp_path, monkeypatch):
    """open_sessions_center: ('open', sid) → átvált; None (Esc) → marad a mostani."""
    import ninsaba.sessions_ui as sui

    tui, agent, console = make_tui(home, tmp_path, Disp(emitting("ok")))
    other = sessmod.new_session_id()
    sessmod.append_message(other, {"role": "user", "content": "másik beszélgetés"}, 0)
    monkeypatch.setattr(sui, "run_sessions_ui", lambda: ("open", other))
    tui.open_sessions_center()
    assert agent.session_id == other
    monkeypatch.setattr(sui, "run_sessions_ui", lambda: None)
    tui.open_sessions_center()
    assert agent.session_id == other


def test_notice_token_red_for_error_in_both_languages():
    """A notice piros színe ne függjön a nyelvtől (angol és magyar hiba-szó is)."""
    from ninsaba.tui import notice_token

    assert notice_token("API error: timeout") == "red"
    assert notice_token("API-hiba: időtúllépés") == "red"
    assert notice_token("ERROR: valami") == "red"
    assert notice_token("[tokens · round 2 · prompt=1]") == "dim"
