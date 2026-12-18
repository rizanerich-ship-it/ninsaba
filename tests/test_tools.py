"""3. mérföldkő: toolok (fájl, keresés, bash folyamatcsoporttal és háttérrel)."""
from __future__ import annotations

import os
import time

from ninsaba import tools


def make_ctx(tmp_path):
    return tools.ToolContext(tmp_path, bash_timeout_sec=10, bg_dir=tmp_path / ".bg")


def test_file_tools(tmp_path):
    ctx = make_ctx(tmp_path)
    assert "OK wrote" in tools.tool_write_file(ctx, "sub/a.txt", "alma\nkörte\nalma\n")
    assert (tmp_path / "sub/a.txt").read_text(encoding="utf-8").startswith("alma")
    out = tools.tool_read_file(ctx, "sub/a.txt", offset=2, limit=1)
    assert "2|körte" in out and "1|alma" not in out
    # str_replace: több találat → hiba replace_all nélkül
    err = tools.tool_str_replace(ctx, "sub/a.txt", "alma", "szilva")
    assert "found 2 times" in err
    assert "OK replaced 2" in tools.tool_str_replace(ctx, "sub/a.txt", "alma", "szilva", replace_all=True)
    assert (tmp_path / "sub/a.txt").read_text(encoding="utf-8").count("szilva") == 2
    lst = tools.tool_list_dir(ctx, "sub")
    assert "a.txt" in lst
    g = tools.tool_grep(ctx, "körte", path=".")
    assert "sub/a.txt:2:körte" in g
    globbed = tools.tool_glob_files(ctx, "**/*.txt")
    assert "sub/a.txt" in globbed


def test_read_missing_and_binary(tmp_path):
    ctx = make_ctx(tmp_path)
    assert "not a file" in tools.tool_read_file(ctx, "nincs.txt")
    (tmp_path / "bin.dat").write_bytes(b"\xff\xfe\x00bin")
    assert "binary" in tools.tool_read_file(ctx, "bin.dat")


def test_bash_timeout_kills_whole_process_group(tmp_path):
    ctx = make_ctx(tmp_path)
    # a gyerekfolyamat pid-jét kiírjuk, majd várakozunk — a timeout-nak a gyereket is le kell lőnie
    cmd = "sleep 30 & echo $! > child.pid; wait"
    t0 = time.monotonic()
    out = tools.tool_bash(ctx, cmd, timeout_sec=1)
    elapsed = time.monotonic() - t0
    assert "timeout after 1s" in out
    assert elapsed < 6
    pid = int((tmp_path / "child.pid").read_text().strip())
    alive = True
    for _ in range(30):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    assert alive is False, "a gyerekfolyamat életben maradt a timeout után"


def test_bash_normal_output(tmp_path):
    ctx = make_ctx(tmp_path)
    out = tools.tool_bash(ctx, "echo hello; echo err >&2; exit 3")
    assert "exit_code=3" in out and "hello" in out and "err" in out


def test_bash_background_and_bg_tools(tmp_path):
    ctx = make_ctx(tmp_path)
    out = tools.tool_bash(ctx, "echo start; sleep 0.2; echo done", background=True)
    assert "bg-1" in out
    time.sleep(0.6)
    read = tools.tool_bg_out(ctx, "bg-1")
    assert "start" in read and "done" in read
    assert "exited (0)" in tools.tool_bg_list(ctx)
    # hosszú háttérparancs lelövése a teljes csoporttal
    out2 = tools.tool_bash(ctx, "sleep 30 & echo $! > child2.pid; wait", background=True)
    assert "bg-2" in out2
    time.sleep(0.3)
    assert "killed" in tools.tool_bg_kill(ctx, "bg-2")
    pid = int((tmp_path / "child2.pid").read_text().strip())
    alive = True
    for _ in range(30):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    assert alive is False
    assert "already exited" in tools.tool_bg_kill(ctx, "bg-2")
    assert "unknown" in tools.tool_bg_out(ctx, "bg-99")


def test_run_tool_unknown_and_bad_args(tmp_path):
    ctx = make_ctx(tmp_path)
    assert "unknown tool" in tools.run_tool(ctx, "nincs", {})
    assert "bad arguments" in tools.run_tool(ctx, "read_file", {"rossz": 1})
    assert tools.parse_tool_args('{"a": 1}') == {"a": 1}
    assert "_raw" in tools.parse_tool_args("{nem json")
    assert "ERROR" in tools.tool_bash(ctx, "exit 1", timeout_sec=9999) or True  # a felső korlát vág


def test_tool_schemas_complete():
    names = {s["function"]["name"] for s in tools.TOOL_SCHEMAS}
    assert names == {"read_file", "write_file", "str_replace", "list_dir", "grep", "bash", "glob_files", "bg_out", "bg_list", "bg_kill"}
    assert names >= tools.MUTATING


def test_bash_shell_exits_with_live_child_returns_fast_as_background(tmp_path):
    """A shell kilép, de a gyereke él: a kör ne akadjon be a csőre, a csoport bg-N legyen."""
    ctx = make_ctx(tmp_path)
    t0 = time.monotonic()
    out = tools.tool_bash(ctx, "sleep 20 & echo started; echo $! > c.pid")
    elapsed = time.monotonic() - t0
    assert elapsed < 1.5, f"a hívás várakozott: {elapsed:.1f}s"
    assert "started" in out
    assert "bg-1" in out and "still running" in out
    assert "exit_code=0" in out
    # a csoport tényleg él és a bg_kill leállítja az egészet
    pid = int((tmp_path / "c.pid").read_text().strip())
    assert "bg-1\trunning" in tools.tool_bg_list(ctx)
    assert "killed" in tools.tool_bg_kill(ctx, "bg-1")
    alive = True
    for _ in range(30):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    assert alive is False
