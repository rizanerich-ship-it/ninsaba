"""Munkamenet-parancsközpont + futó-pid jelölés + átnevezés tesztjei."""
from __future__ import annotations

import os
import time

import pytest

from ninsaba import config as cfgmod, i18n, session as sessmod
from ninsaba.sessions_ui import SessionsUI


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("NINSABA_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("NINSABA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    i18n.set_lang("en")
    yield tmp_path
    i18n.set_lang("en")


def _mk(sid_suffix: str, cwd: str, text: str, *, age: float = 0.0) -> str:
    sid = sessmod.new_session_id() + "-" + sid_suffix
    sessmod.write_meta(sid, cwd=cwd, model="m1", name="N")
    sessmod.append_message(sid, {"role": "user", "content": text}, 1)
    sessmod.append_message(sid, {"role": "assistant", "content": "ok"}, 1)
    if age:
        p = sessmod.journal_path(sid)
        old = time.time() - age
        os.utime(p, (old, old))
    return sid


def test_ui_filtering_grouping_and_selection(home):
    a = _mk("a", "/proj/a", "első szia", age=5)
    b = _mk("b", "/proj/b", "második python", age=10)
    ui = SessionsUI()
    assert len(ui.filtered()) == 2
    ui.move(1)
    assert ui.current()["session"] == b  # legfrissebb elöl, a b a második
    ui.set_query("python")
    assert [r["session"] for r in ui.filtered()] == [b]
    ui.set_query("")
    ui.toggle_group()
    cwds = [r["cwd"] for r in ui.filtered()]
    assert cwds == sorted(cwds)  # mappa szerint csoportosítva
    ui.toggle_group()
    ui.cycle_scope()
    assert ui.scope == "today"
    assert len(ui.filtered()) >= 1
    ui.do_open()
    assert ui.result and ui.result[0] == "open"


def test_ui_scope_today_hides_old_and_running_filters(home):
    old = _mk("old", "/p", "régi", age=2 * 86_400)
    fresh = _mk("fresh", "/p", "friss")
    # futó jelölés: élő pid
    sessmod.write_pid_record(fresh, cwd="/p", model="m1")
    try:
        ui = SessionsUI()
        ui.cycle_scope()  # today
        ids = [r["session"] for r in ui.filtered()]
        assert old not in ids and fresh in ids
        ui.cycle_scope()  # running
        ids = [r["session"] for r in ui.filtered()]
        assert ids == [fresh] and ui.current()["running"] is True
    finally:
        sessmod.remove_pid_record()


def test_running_sessions_prunes_dead_pid_files(home):
    sessmod.write_pid_record("s1", cwd="/p", model="m1")  # a saját élő pidünk
    alive = sessmod.running_sessions()
    assert alive == {"s1": os.getpid()}
    # holt pid fájlja
    dead = sessmod.pid_record_file(999_999)
    dead.write_text('{"pid": 999999, "session": "s2"}', encoding="utf-8")
    assert "s2" not in sessmod.running_sessions()
    assert not dead.exists()
    sessmod.remove_pid_record()


def test_ui_rename_trash_and_running_protection(home):
    sid = _mk("x", "/p", "átnevezendő")
    ui = SessionsUI()
    ui.set_query("átnevezendő")
    assert ui.current()["session"] == sid
    assert ui.do_rename("Fontos munkamenet") is True
    rows = sessmod.list_sessions()
    assert any(r["session"] == sid and r["title"] == "Fontos munkamenet" for r in rows)
    assert ui.left_lines()  # a cím megjelenik a listában
    # futó munkamenet nem tehető kukába
    sessmod.write_pid_record(sid, cwd="/p", model="m1")
    try:
        assert ui.do_trash() is False
        assert "running" in ui.status.lower()
    finally:
        sessmod.remove_pid_record()
    assert ui.do_trash() is True
    assert not sessmod.journal_path(sid).exists()
    assert any(sid in p.name for p in sessmod.list_trash())


def test_ui_keyboard_smoke_with_pipe_input(home):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    a = _mk("one", "/p1", "első", age=5)
    b = _mk("two", "/p2", "második", age=10)
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=DummyOutput()):
            ui = SessionsUI()
            app = ui.build_app()
            # le (második sor), majd Enter
            pipe.send_text("\x1b[B\r")
            app.run()
    assert ui.result == ("open", b)

    # 'n' = új munkamenet
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=DummyOutput()):
            ui = SessionsUI()
            app = ui.build_app()
            pipe.send_text("n")
            app.run()
    assert ui.result == ("new", None)

    # 'q' = kilépés
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=DummyOutput()):
            ui = SessionsUI()
            app = ui.build_app()
            pipe.send_text("q")
            app.run()
    assert ui.result is None

    # "/" keresés + szöveg + Enter: a szűrő beáll
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=DummyOutput()):
            ui = SessionsUI()
            app = ui.build_app()
            pipe.send_text("/második\r")
            pipe.send_text("q")
            app.run()
    assert ui.query == "második"


def test_ui_restore_undoes_trash(home):
    sid = _mk("r1", "/p", "visszahozando")
    ui = SessionsUI()
    ui.set_query("visszahozando")
    # üres kukából nincs mit visszaállítani
    assert ui.do_restore() is False
    assert ui.status
    assert ui.do_trash() is True
    assert not sessmod.journal_path(sid).exists()
    # 'u' = a legutóbb kukázott visszaállítása
    assert ui.do_restore() is True
    assert sessmod.journal_path(sid).exists()
    assert sid in ui.status
    assert any(r["session"] == sid for r in sessmod.list_sessions())
    # a már visszaállított után a kuka üres: újabb 'u' nem csinál semmit
    assert ui.do_restore() is False


def test_ui_restore_earlier_trash_when_no_last(home):
    sid = _mk("r2", "/p", "korabban kukazott")
    # másik felületi példány tette kukába (nincs _last_trashed)
    assert sessmod.trash_session(sid) is not None
    ui = SessionsUI()
    assert ui.do_restore() is True
    assert sessmod.journal_path(sid).exists()


def test_ui_keyboard_restore_with_u(home):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    sid = _mk("k1", "/p", "billentyu")
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=DummyOutput()):
            ui = SessionsUI()
            app = ui.build_app()
            pipe.send_text("duq")  # d = kuka, u = vissza, q = kilépés
            app.run()
    assert sessmod.journal_path(sid).exists()
    assert "Restored" in ui.status


def test_ui_restore_picks_last_trashed_not_newest_written(home):
    """A tartalék ág a LEGUTÓBB KUKÁZOTTAT hozza vissza, nem a legfrissebben írtat."""
    old = _mk("oldw", "/p", "regi beszelgetes", age=3 * 86_400)
    new = _mk("neww", "/p", "frissen irt")
    # előbb a frissen írt kerül a kukába, UTÁNA a régi (ez a legutóbb kukázott)
    assert sessmod.trash_session(new) is not None
    assert sessmod.trash_session(old) is not None
    ui = SessionsUI()
    assert ui.do_restore() is True
    assert sessmod.journal_path(old).exists()
    assert not sessmod.journal_path(new).exists()


def test_list_trash_same_second_tiebreak(home):
    """Azonos másodpercben kukázottak: a '-N' toldalékos a későbbi → az áll elöl."""
    from ninsaba import config as cfgmod

    tdir = cfgmod.trash_dir()
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "20261219-004349-abc.jsonl").write_text("{}\n", encoding="utf-8")
    (tdir / "20261219-004349-abc-1.jsonl").write_text("{}\n", encoding="utf-8")
    names = [p.name for p in sessmod.list_trash()]
    assert names == ["20261219-004349-abc-1.jsonl", "20261219-004349-abc.jsonl"]


def test_trash_stamp_is_microsecond_precise(home):
    """Két gyors kukázás ugyanabban a másodpercben is időrendben marad (nem az id ábécéje dönt)."""
    a = _mk("zzz", "/p", "elso kukazott")
    b = _mk("aaa", "/p", "masodik kukazott")
    dst_a = sessmod.trash_session(a)
    dst_b = sessmod.trash_session(b)
    assert dst_a and dst_b
    # a név bélyege mikroszekundumos: 8+1+12 jegy, majd kötőjel
    assert dst_b.name[:21].isdigit() or (dst_b.name[:8] + dst_b.name[9:21]).isdigit()
    assert sessmod.list_trash()[0] == dst_b
    # a restore_session a bélyeges névből a helyes session id-t adja vissza
    assert sessmod.restore_session(dst_b.name) == b


def test_ui_restore_last_of_rapid_trash_repeated(home):
    """10 egymás utáni futás: két azonnali 'd' után az 'u' mindig a másodikként kukázottat hozza."""
    for i in range(10):
        a = _mk(f"a{i}", "/p", f"elso {i}")
        b = _mk(f"b{i}", "/p", f"masodik {i}")
        assert sessmod.trash_session(a) is not None
        assert sessmod.trash_session(b) is not None
        ui = SessionsUI()
        assert ui.do_restore() is True
        assert sessmod.journal_path(b).exists(), f"{i}. futás: nem a legutóbb kukázott jött vissza"
        assert not sessmod.journal_path(a).exists()
        # takarítás a következő kör elől
        for sid in (a, b):
            p = sessmod.journal_path(sid)
            if p.exists():
                p.unlink()
        for p in sessmod.list_trash():
            p.unlink()


def test_ui_detail_lines_are_separate_lines(home):
    """A jobb oldali részletek soronként jelennek meg (a FormattedTextControl csak a \\n-ből tör)."""
    sid = _mk("det", "/proj/det", "részlet szöveg")
    ui = SessionsUI()
    frags = ui.right_lines()
    text = "".join(t for _, t in frags)
    lines = text.split("\n")
    assert len(lines) == len(frags)  # minden (stílus, szöveg) darab külön sor
    assert f"{i18n.t('sessions.f_session')}: {sid}" in lines
    assert any(ln.startswith(f"{i18n.t('sessions.f_cwd')}: ") for ln in lines)
    assert any(ln.startswith(f"{i18n.t('sessions.f_model')}: ") for ln in lines)
    assert not any(i18n.t("sessions.f_session") in a and i18n.t("sessions.f_cwd") in a for a in lines)


def test_ui_list_lines_are_separate_lines(home):
    _mk("l1", "/p1", "első")
    _mk("l2", "/p2", "második")
    ui = SessionsUI()
    frags = ui.left_lines()
    text = "".join(t for _, t in frags)
    assert text.count("\n") == len(frags) - 1
    assert text.split("\n")[-1]  # az utolsó sor után nincs üres darab


def test_ui_frame_titles_come_from_locales(home, monkeypatch):
    """A két keret címe a nyelvi fájlból jön (nincs beégetett angol cím)."""
    _mk("fr", "/p", "keret")
    seen: list[str] = []
    real_t = i18n.t

    def spy(key: str, **kw: object) -> str:
        seen.append(key)
        return real_t(key, **kw)

    monkeypatch.setattr(i18n, "t", spy)
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=DummyOutput()):
            SessionsUI().build_app()
    assert "sessions.frame_list" in seen
    assert "sessions.frame_details" in seen
    for lang in ("en", "hu"):
        data = i18n.load_lang(lang)
        assert data.get("sessions.frame_list")
        assert data.get("sessions.frame_details")
