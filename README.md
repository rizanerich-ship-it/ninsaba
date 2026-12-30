# Ninsaba

*Hungarian version: [README.hu.md](https://github.com/rizanerich-ship-it/ninsaba/blob/main/README.hu.md)*

Provider-independent, open-source (MIT) coding CLI — modelled after the DeepSeek CLI.
It works with any OpenAI-compatible API: you choose the provider (OpenAI, DeepSeek, Groq,
OpenRouter, a local Ollama / LM Studio, …), the API base URL, the key and the model name on
first start. The program is not tied to any single model or provider.

Website: <https://amara.zone/en/ninsaba.html>

## Features

- **Interactive chat** with streamed answers, a thinking indicator and colours
  (Tokyo Night theme: 24-bit → 256-colour → no colour; `NO_COLOR` respected).
- **Tools:** `read_file`, `write_file`, `str_replace`, `list_dir`, `grep`, `glob_files`,
  `bash` (with its own process group: on timeout the whole group is stopped; long-running
  commands can be started in the background with `background=true`: `bg_out`, `bg_list`,
  `bg_kill`).
- **Permission gate** (`ask` / `full`): in `ask` mode every mutating step asks first:
  `y` = once, `a` = always in this session, `m` = always (saved to the config),
  `n` = no. In `full` mode everything runs without asking.
- **Session journal:** every conversation is stored as JSONL under
  `~/.local/share/ninsaba/sessions/`; resume with `--continue` (latest) or
  `--resume <id>`. Trash: sessions go to the program's own `trash/` directory.
- **Session centre** (`ninsaba sessions`): list + details, running sessions marked,
  rename, trash, search, filter (all / last 24 h / running), group by directory.
- **History handling:** the model's context window (`context_window`) sets the ceiling;
  above it, summary compaction runs first (at most one call per turn), with a
  hysteresis cut as fallback.
- **Memory:** manual `~/.config/ninsaba/MEMORY.md` (the program never writes it) + automatic
  `MEMORY.auto.md` (end-of-session extract: at most 5 facts, with a secret filter,
  date + session id; if it did not run on exit, the next start catches up).
- **Speed / retry:** first-data and idle timers, exponential backoff
  (429/5xx/network error/idle), visible retry indicator; 401/402/403/400 fail immediately.
- **Tokens and cost:** after each answer `[tokens · turn N · prompt=… · cache=… · out=…]`,
  an aggregate line at the bottom; an ~$ estimate if `prices` is filled in.
- **Language:** hu / en interface (`lang` in the config or the system `LANG`).
- **The first release is for Linux.**

## Installation (Linux)

From PyPI:

    pipx install ninsaba

From source:

    cd ninsaba
    python3 -m venv .venv
    .venv/bin/pip install .
    .venv/bin/ninsaba

To run it from anywhere as `ninsaba`, put it on your PATH, e.g.:

    ln -s "$PWD/.venv/bin/ninsaba" ~/.local/bin/ninsaba

(`~/.local/bin` must be on PATH), or install with pipx:

    pipx install .

or for development:

    python3 -m venv .venv
    .venv/bin/pip install -e .
    .venv/bin/python -m pytest -q tests/

## First start

    ninsaba

The wizard asks, in order: the assistant's name, the API key (optional — Enter = none,
e.g. for a local Ollama; the key is stored in `~/.config/ninsaba/api_key` with mode 0600,
NEVER in the config), the API base URL (exactly as your provider gives it, e.g.
`https://api.openai.com/v1` or `https://api.deepseek.com`), the model name, and the
permission gate state (**mandatory** choice: `i` = ask, `t` = full access;
you cannot continue with Enter).

A `GET <base_url>/models` probe is sent to the URL — it only checks that the endpoint is
alive; the program does not modify the URL. You can also supply the key from the
environment: `NINSABA_API_KEY` (it takes precedence over the file).

## Usage

    ninsaba                      # interactive chat
    ninsaba "one task"           # run one task, then exit
    ninsaba --init               # ask the setup questions again
    ninsaba --continue           # resume the latest session
    ninsaba --resume <id>        # resume a session (the id prefix is enough)
    ninsaba --list               # list saved sessions
    ninsaba sessions             # session centre (full screen)
    ninsaba --config-dir DIR     # put every file (config, journal, memory) under DIR
    ninsaba --version

### Keys in interactive mode

- **Enter** = send · **Alt+Enter** or **Ctrl+J** = new line (multi-line input)
- **Ctrl+C** = interrupt the running answer (the part received so far is kept);
  twice in a row (within 1.5 s) = exit
- **↑ / ↓** = input history (saved in `~/.local/share/ninsaba/history`)

### Slash commands

| Command | What it does |
| --- | --- |
| `/help` | list the commands |
| `/model [name]` | show / set the model (without a name: pick from the provider's list) |
| `/base-url [url]` | show / set the API base URL |
| `/system [text]` | extra system instruction |
| `/name [name]` | the assistant's name |
| `/cwd [dir]` | show / change the working directory |
| `/ask` · `/yolo` | permission gate: ask (`ask`) or full access (`full`) |
| `/clear` | start a clean conversation (the old journal is kept) |
| `/copy` | copy the last answer to the clipboard (wl-copy / xclip / xsel / pbcopy / OSC 52) |
| `/memory` | show the memory files |
| `/compact` | compact the history now |
| `/sessions` | session centre (same as ← at an empty prompt) |
| `/init` | ask the setup questions again |
| `/exit` | exit |

### Session centre keys (`ninsaba sessions`)

`↑`/`↓` (or `k`/`j`) move · **Enter** open · **n** new session ·
**r** rename · **d** trash · **u** restore the last trashed session · **Tab** filter (all / 24 h / running) · `/` search ·
**g** group by directory · **?** help · **q**/`Esc` exit.
Running sessions are marked with `●` (from the running process's `<pid>.json` file).

## Config

`~/.config/ninsaba/config.json` (every key is optional, defaults are built in;
`base_url` and `model` default to empty — the first wizard fills them in):

```json
{
  "name": "Ninsaba",
  "base_url": "",
  "model": "",
  "system": "",
  "temperature": 0.2,
  "max_tokens": 8192,
  "max_rounds": 300,
  "context_window": 128000,
  "history_low_ratio": 0.6,
  "memory_enabled": true,
  "auto_memory": true,
  "memory_file": "",
  "memory_max_bytes": 16384,
  "lang": "",
  "theme": "tokyo-night",
  "show_token_usage": true,
  "prices": {},
  "stream_first_ms": 60000,
  "stream_idle_ms": 90000,
  "stream_max_retries": 5,
  "bash_timeout_sec": 120,
  "tool_output_max_chars": 40000,
  "tool_repeat_limit": 3,
  "always_allow_tools": []
}
```

- **`permission_mode`** (`"ask"` / `"full"`): there is NO default — the first wizard asks;
  if missing from the config, the program asks interactively, and in non-interactive mode
  it stops and prints what needs to be set.
- **`context_window`** (tokens): the history ceiling is computed from it (window × 0.6 × 3
  characters); a separate `history_max_chars` overrides it.
- **`prices`**: `{"input_per_m": …, "cached_per_m": …, "output_per_m": …}` (USD / 1M tokens)
  — an ~$ estimate is given only when all three are set.
- **`theme`**: `tokyo-night` (dark) or `tokyo-night-day` (light).

## Files

- `~/.config/ninsaba/config.json` — settings (WITHOUT the API key)
- `~/.config/ninsaba/api_key` — the API key (0600), if you asked for it to be saved
- `~/.config/ninsaba/MEMORY.md` — manual memory (the program never writes it)
- `~/.config/ninsaba/MEMORY.auto.md` — automatic notes
- `~/.local/share/ninsaba/sessions/` — session journals (JSONL) and `<pid>.json` running markers
- `~/.local/share/ninsaba/trash/` — trashed sessions
- `~/.local/share/ninsaba/history` — input history
- `~/.local/share/ninsaba/bg/` — background command output

## Development

    python3 -m pytest -q tests/

The tests are isolated: `NINSABA_CONFIG_DIR` / `NINSABA_DATA_DIR` (or `--config-dir`)
point to a separate directory, the network is provided by a mock server running in a
thread inside the test, and the PTY test (`tests/test_pty.py`) runs the CLI on a real pty.

## Licence and credits

MIT — see `LICENSE`.

The colours come from the **Tokyo Night** palette (MIT, © enkia,
https://github.com/tokyo-night/tokyo-night-vscode-theme). The layout follows lessons from
the DeepSeek CLI, Claude Code and Codex sessions (the session centre idea comes from
Codex); the program is a clean, independent implementation.
