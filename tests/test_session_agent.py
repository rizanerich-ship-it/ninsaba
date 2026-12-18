"""3. mérföldkő: munkamenet-napló, kuka, agent-hurok (fake stream)."""
from __future__ import annotations

import json

import pytest

from ninsaba import agent as agent_mod
from ninsaba import api, config as cfgmod, session
from ninsaba.agent import Agent, Hooks


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("NINSABA_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("NINSABA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    from ninsaba import i18n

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


class FakeStream:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, **kw):
        snap = dict(kw)
        snap["messages"] = [dict(m) for m in kw.get("messages", [])]
        self.calls.append(snap)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        if callable(r):
            return r(kw)
        if r.text and kw.get("on_text"):
            parts = r.text.split("|")
            for ch in parts:
                kw["on_text"](ch)
            return api.ChatResult(
                text="".join(parts),
                tool_calls=r.tool_calls,
                finish_reason=r.finish_reason,
                usage=r.usage,
            )
        return r


def text_reply(text, usage=None):
    return api.ChatResult(text=text, usage=usage)


def tool_reply(*calls):
    tcs = []
    for i, (name, args) in enumerate(calls):
        tcs.append(
            {
                "id": f"call_{i}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        )
    return api.ChatResult(text="", tool_calls=tcs, finish_reason="tool_calls")


# --- session ---------------------------------------------------------------

def test_session_journal_trash_restore(home):
    sid = session.new_session_id()
    session.write_meta(sid, cwd="/tmp", model="m1", name="N")
    session.append_message(sid, {"role": "user", "content": "szia"}, 1)
    session.append_message(sid, {"role": "assistant", "content": "pá"}, 1)
    meta, msgs = session.read_journal(sid)
    assert meta["cwd"] == "/tmp" and meta["model"] == "m1"
    assert [m["content"] for m in msgs] == ["szia", "pá"]
    listed = session.list_sessions()
    assert listed[0]["session"] == sid and listed[0]["turns"] == 1
    dst = session.trash_session(sid)
    assert dst is not None and not session.journal_path(sid).exists()
    assert [p.name for p in session.list_trash()] == [dst.name]
    restored = session.restore_session(dst.name)
    assert restored == sid
    assert session.journal_path(sid).is_file()


def test_pair_up_drops_unfinished_tool_turn(home):
    sid = session.new_session_id()
    session.append_message(sid, {"role": "user", "content": "q"}, 1)
    session.append_message(
        sid,
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}},
                {"id": "c2", "type": "function", "function": {"name": "bash", "arguments": "{}"}},
            ],
        },
        1,
    )
    session.append_message(sid, {"role": "tool", "tool_call_id": "c1", "content": "ok"}, 1)
    session.append_message(sid, {"role": "tool", "tool_call_id": "c9", "content": "árva"}, 1)
    msgs = session.load_messages(sid)
    assert [m["role"] for m in msgs] == ["user"]
    # a lezárt kör megmarad
    session.append_message(sid, {"role": "tool", "tool_call_id": "c2", "content": "ok"}, 1)
    msgs = session.load_messages(sid)
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool", "tool"]


# --- agent -----------------------------------------------------------------

def test_agent_simple_turn_and_journal(home, tmp_path):
    events = []
    hooks = Hooks()
    hooks.on_text = events.append
    hooks.on_notice = events.append
    usage = api.Usage(prompt_tokens=10, completion_tokens=5, cached_tokens=8)
    cfg = make_cfg(show_token_usage=True)
    fake = FakeStream([api.ChatResult(text="Szia|, világ", usage=usage)])
    ag = Agent(cfg, cwd=tmp_path, hooks=hooks, stream_fn=fake)
    out = ag.run_turn("köszönj")
    assert out == "Szia, világ"
    assert events[0] == "Szia" and "világ" in events[1]
    assert any("prompt=10" in e and "cache=8" in e for e in events)
    assert fake.calls[0]["tools"] == agent_mod.tools.TOOL_SCHEMAS
    msgs = session.load_messages(ag.session_id)
    assert msgs[0] == {"role": "user", "content": "köszönj"}
    assert msgs[1]["role"] == "assistant" and msgs[1]["content"] == "Szia, világ"


def test_agent_tool_loop_records_tool_result(home, tmp_path):
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    cfg = make_cfg()
    fake = FakeStream([tool_reply(("read_file", {"path": "a.txt"})), text_reply("kész")])
    ag = Agent(cfg, cwd=tmp_path, stream_fn=fake)
    out = ag.run_turn("olvasd")
    assert out == "kész"
    tool_msgs = [m for m in ag.messages if m.get("role") == "tool"]
    assert len(tool_msgs) == 1
    assert "hello" in tool_msgs[0]["content"] and tool_msgs[0]["tool_call_id"] == "call_0"
    assert fake.calls[1]["messages"][-1]["role"] == "tool"


def test_agent_ask_mode_rejects_and_approves(home, tmp_path):
    cfg = make_cfg(permission_mode="ask")
    asked = []

    def approve(name, args):
        asked.append(name)
        return "n"

    hooks = Hooks()
    hooks.approve = approve
    fake = FakeStream(
        [
            tool_reply(("write_file", {"path": "x.txt", "content": "nem"})),
            text_reply("ok"),
        ]
    )
    ag = Agent(cfg, cwd=tmp_path, hooks=hooks, stream_fn=fake)
    ag.run_turn("írj")
    assert not (tmp_path / "x.txt").exists()
    assert asked == ["write_file"]
    tool_msg = [m for m in ag.messages if m.get("role") == "tool"][0]
    assert "Rejected" in tool_msg["content"]

    # "a" = munkamenetre: a második write már nem kérdez
    asked.clear()
    hooks2 = Hooks()
    hooks2.approve = lambda name, args: (asked.append(name) or "a")
    fake2 = FakeStream(
        [
            tool_reply(("write_file", {"path": "y.txt", "content": "igen"})),
            tool_reply(("write_file", {"path": "z.txt", "content": "is"})),
            text_reply("kész"),
        ]
    )
    ag2 = Agent(cfg, cwd=tmp_path, hooks=hooks2, stream_fn=fake2)
    ag2.run_turn("írj kettőt")
    assert asked == ["write_file"]
    assert (tmp_path / "y.txt").read_text() == "igen" and (tmp_path / "z.txt").read_text() == "is"
    # "a" NEM kerül a configba
    assert "always_allow_tools" not in json.loads(cfgmod.config_file().read_text(encoding="utf-8")) if cfgmod.config_file().exists() else True


def test_agent_always_m_is_saved_to_config(home, tmp_path):
    cfg = make_cfg(permission_mode="ask")
    asked = []

    def approve(name, args):
        asked.append(name)
        return "m"

    hooks = Hooks()
    hooks.approve = approve
    fake = FakeStream([tool_reply(("write_file", {"path": "a.txt", "content": "1"})), text_reply("kész")])
    ag = Agent(cfg, cwd=tmp_path, hooks=hooks, stream_fn=fake)
    ag.run_turn("írj")
    assert (tmp_path / "a.txt").read_text() == "1"
    saved = json.loads(cfgmod.config_file().read_text(encoding="utf-8"))
    assert "write_file" in saved["always_allow_tools"]
    # a következő munkamenetben (új Agent, új config) már NEM kérdez
    asked.clear()
    cfg2 = make_cfg(permission_mode="ask")
    assert "write_file" in (cfg2.get("always_allow_tools") or [])
    hooks2 = Hooks()
    hooks2.approve = lambda name, args: (asked.append("MEGHÍVVA") or "n")
    fake2 = FakeStream([tool_reply(("write_file", {"path": "b.txt", "content": "2"})), text_reply("ok")])
    ag2 = Agent(cfg2, cwd=tmp_path, hooks=hooks2, stream_fn=fake2)
    ag2.run_turn("megint")
    assert asked == []
    assert (tmp_path / "b.txt").read_text() == "2"


def test_agent_repeat_guard_blocks_third_identical_call(home, tmp_path):
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    cfg = make_cfg()
    notices = []
    hooks = Hooks()
    hooks.on_notice = notices.append
    same = ("read_file", {"path": "a.txt"})
    fake = FakeStream(
        [tool_reply(same), tool_reply(same), tool_reply(same), text_reply("elég")]
    )
    ag = Agent(cfg, cwd=tmp_path, hooks=hooks, stream_fn=fake)
    out = ag.run_turn("olvasd")
    assert out == "elég"
    tool_msgs = [m for m in ag.messages if m.get("role") == "tool"]
    assert len(tool_msgs) == 3
    assert "NOT executed" in tool_msgs[2]["content"]
    assert len(tool_msgs[0]["content"]) > 20  # az első kettő tényleg lefutott
    assert any("repeated" in n for n in notices)


def test_agent_tools_400_falls_back_without_tools(home, tmp_path):
    cfg = make_cfg()
    notices = []
    hooks = Hooks()
    hooks.on_notice = notices.append
    fake = FakeStream(
        [
            api.APIError("API HTTP 400: tools not supported", status=400),
            text_reply("toolok nélkül"),
        ]
    )
    ag = Agent(cfg, cwd=tmp_path, hooks=hooks, stream_fn=fake)
    out = ag.run_turn("szia")
    assert out == "toolok nélkül"
    assert "tools" in fake.calls[0] and "tools" not in fake.calls[1]
    assert ag.tools_disabled is True


def test_agent_system_prompt_has_memory_and_project(home, tmp_path):
    cfgdir = cfgmod.config_dir()
    cfgdir.mkdir(parents=True, exist_ok=True)
    cfgmod.default_memory_file().write_text("- tény: a teszt zöld", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("Projekt szabály: magyarul.", encoding="utf-8")
    cfg = make_cfg()
    fake = FakeStream([text_reply("ok")])
    ag = Agent(cfg, cwd=tmp_path, stream_fn=fake)
    sys_msg = ag.messages[0]["content"]
    assert "tény: a teszt zöld" in sys_msg and "<ninsaba_memory>" in sys_msg
    assert "Projekt szabály: magyarul." in sys_msg and "project_instructions" in sys_msg
    assert str(tmp_path) in sys_msg


def test_agent_401_propagates(home, tmp_path):
    cfg = make_cfg()
    fake = FakeStream([api.APIError("API HTTP 401: bad key", status=401)])
    ag = Agent(cfg, cwd=tmp_path, stream_fn=fake)
    with pytest.raises(api.APIError):
        ag.run_turn("szia")
    # a hiba után a naplóban ott a user üzenet, de nincs félbehagyott assistant
    roles = [m["role"] for m in session.load_messages(ag.session_id)]
    assert roles == ["user"]


def test_agent_compaction_summarizes_old_part(home, tmp_path):
    cfg = make_cfg(history_max_chars=2120, history_low_ratio=0.5, show_token_usage=False)
    notices = []
    hooks = Hooks()
    hooks.on_notice = notices.append
    long_text = "x" * 800

    def dispatch(kw):
        if kw["messages"][0]["role"] == "system" and "SUMMARY" in kw["messages"][0]["content"]:
            return api.ChatResult(text="ÖSSZEFOGLALÓ")
        users = [m["content"] for m in kw["messages"] if m.get("role") == "user"]
        return api.ChatResult(text="A:" + users[-1][:10])

    class Disp:
        def __init__(self):
            self.calls = []
        def __call__(self, **kw):
            self.calls.append(dict(kw))
            return dispatch(kw)

    fake = Disp()
    ag = Agent(cfg, cwd=tmp_path, hooks=hooks, stream_fn=fake)
    ag.run_turn(long_text)
    ag.run_turn(long_text)
    assert len(ag.messages) >= 5
    out = ag.run_turn("harmadik kör")
    assert out.startswith("A:harmadik")
    assert any("summary compaction" in n for n in notices)
    assert any("ÖSSZEFOGLALÓ" in str(m.get("content")) for m in ag.messages)
    # a friss kör user üzenete megmaradt
    assert any(m.get("content") == "harmadik kör" for m in ag.messages)
    # a napló is a tömörített állapotot tükrözi (nincs duplikáció)
    journal = session.load_messages(ag.session_id)
    assert any("ÖSSZEFOGLALÓ" in str(m.get("content")) for m in journal)
    assert sum(1 for m in journal if m.get("role") == "user" and m.get("content") == "harmadik kör") == 1


def test_session_rewrite_messages_keeps_meta(home):
    sid = session.new_session_id()
    session.write_meta(sid, cwd="/tmp/w", model="m", name="N")
    session.append_message(sid, {"role": "user", "content": "régi"}, 1)
    session.rewrite_messages(sid, [{"role": "user", "content": "[SUMMARY]"}], turn=2)
    meta, msgs = session.read_journal(sid)
    assert meta["cwd"] == "/tmp/w"
    assert [m["content"] for m in msgs] == ["[SUMMARY]"]
