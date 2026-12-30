# Ninsaba

*English version: [README.md](README.md)*

Szolgáltató-független, nyílt kódú (MIT) coding CLI — a DeepSeek CLI-jének mintájára.
OpenAI-kompatibilis API-val működik: a szolgáltatót (OpenAI, DeepSeek, Groq, OpenRouter,
helyi Ollama/LM Studio, …), az API-címet, a kulcsot és a modellnevet te adod meg az első
indításkor. A program nem kötődik egyetlen modellhez vagy szolgáltatóhoz.

Weboldal: <https://amara.zone/ninsaba.html>

## Mit tud

- **Interaktív beszélgetés** streamelt válasszal, gondolkodik-jelzővel, színekkel
  (Tokyo Night téma: 24 bit → 256 szín → szín nélkül; `NO_COLOR` tiszteletben tartva).
- **Toolok:** `read_file`, `write_file`, `str_replace`, `list_dir`, `grep`, `glob_files`,
  `bash` (saját folyamatcsoporttal: időtúllépéskor az egész csoport leáll; hosszú
  parancs `background=true`-val háttérbe indítható: `bg_out`, `bg_list`, `bg_kill`).
- **Engedély-kapu** (`ask` / `full`): `ask` módban minden mutáló lépés előtt kérdez:
  `y` = egyszer, `a` = ebben a munkamenetben mindig, `m` = mindig (a configba mentve),
  `n` = nem. `full` módban minden kérdés nélkül fut.
- **Munkamenet-napló:** minden beszélgetés JSONL-ben a `~/.local/share/ninsaba/sessions/`
  alatt; folytatás: `--continue` (legutóbbi) vagy `--resume <id>`. Kuka: a saját
  `trash/` mappába kerül.
- **Munkamenet-parancsközpont** (`ninsaba sessions`): lista + részletek, futó munkamenetek
  jelölése, átnevezés, kuka, keresés, szűrő (összes / 24 óra / futó), csoportosítás mappa szerint.
- **Előzmény-kezelés:** a modell kontextus-ablaka (`context_window`) határozza meg a
  plafont; efelett előbb összefoglaló-tömörítés (körönként legfeljebb egy hívás),
  tartalék hiszterézises vágás.
- **Memória:** kézi `~/.config/ninsaba/MEMORY.md` (a program sosem írja) + önműködő
  `MEMORY.auto.md` (munkamenet-végi kivonat: legfeljebb 5 tény, titok-szűrővel,
  dátum + munkamenet azonosítóval; ha kilépéskor nem futott le, a következő indítás pótolja).
- **Sebesség / újrapróba:** első-adat és csend időzítő, exponenciális backoff
  (429/5xx/hálózati hiba/csend), látható újrapróbálás-jelzés; 401/402/403/400 azonnali hiba.
- **Tokenek és költség:** a válaszok után `[tokenek · kör N · prompt=… · cache=… · out=…]`,
  a sor alatti sávban összegzés; ~$ becslés, ha a `prices` ki van töltve.
- **Nyelv:** hu / en felület (`lang` a configban vagy a rendszer `LANG`-ja).
- **Az első változat Linuxra készült.**

## Telepítés (Linux)

PyPI-ról:

    pipx install ninsaba

Forrásból:

    cd ninsaba
    python3 -m venv .venv
    .venv/bin/pip install .
    .venv/bin/ninsaba

Hogy bárhonnan elég legyen a `ninsaba` szó, tedd a PATH-ra, például:

    ln -s "$PWD/.venv/bin/ninsaba" ~/.local/bin/ninsaba

(a `~/.local/bin` legyen a PATH-ban), vagy telepítsd pipx-szel:

    pipx install .

vagy fejlesztéshez:

    python3 -m venv .venv
    .venv/bin/pip install -e .
    .venv/bin/python -m pytest -q tests/

## Első indítás

    ninsaba

A wizard sorban megkérdezi: az asszisztens neve, API kulcs (opcionális — Enter = nincs,
pl. helyi Ollamához; a kulcs a `~/.config/ninsaba/api_key` fájlba kerül 0600 joggal,
a configba SOHA), API cím (base_url — pontosan, ahogy a szolgáltató adja, pl.
`https://api.openai.com/v1` vagy `https://api.deepseek.com`), modell neve, és az
engedély-kapu állása (**kötelező** választás: `i` = kérdez, `t` = teljes hozzáférés;
Enterrel nem lehet továbblépni).

A címre egy `GET <base_url>/models` próba fut — ez csak jelzi, hogy a cím él; a címet
a program nem módosítja. A kulcsot adhatod a környezetben is: `NINSABA_API_KEY`
(az elsőbbséget élvez a fájllal szemben).

## Használat

    ninsaba                      # interaktív beszélgetés
    ninsaba "egy feladat"        # egy feladat, utána kilép
    ninsaba --init               # a beállító kérdések újra
    ninsaba --continue           # a legutóbbi munkamenet folytatása
    ninsaba --resume <id>        # egy munkamenet folytatása (elég a kezdete)
    ninsaba --list               # mentett munkamenetek listája
    ninsaba sessions             # munkamenet-parancsközpont (teljes képernyő)
    ninsaba --config-dir DIR     # minden fájl (config, napló, memória) oda kerül
    ninsaba --version

### Billentyűk az interaktív módban

- **Enter** = küldés · **Alt+Enter** vagy **Ctrl+J** = új sor (többsoros bevitel)
- **Ctrl+C** = a folyó válasz megszakítása (a már megkapott rész megmarad);
  kétszer egymás után (1,5 mp-en belül) = kilépés
- **↑ / ↓** = a bevitel előzménye (mentve: `~/.local/share/ninsaba/history`)

### /parancsok

| Parancs | Mit tesz |
| --- | --- |
| `/help` | a parancsok listája |
| `/model [név]` | a modell megtekintése / beállítása (név nélkül: választás a szolgáltató listájából) |
| `/base-url [cím]` | az API cím megtekintése / beállítása |
| `/system [szöveg]` | kiegészítő rendszer-utasítás |
| `/name [név]` | az asszisztens neve |
| `/cwd [mappa]` | a munkakönyvtár megtekintése / váltása |
| `/ask` · `/yolo` | engedély-kapu: kérdez (`ask`) vagy teljes hozzáférés (`full`) |
| `/clear` | tiszta beszélgetés kezdése (a régi napló megmarad) |
| `/copy` | az utolsó válasz a vágólapra (wl-copy / xclip / xsel / pbcopy / OSC 52) |
| `/memory` | a memóriafájlok megtekintése |
| `/compact` | az előzmény tömörítése most |
| `/sessions` | a munkamenet-központ (mint ← üres promptnál) |
| `/init` | a beállító kérdések újra |
| `/exit` | kilépés |

### A munkamenet-parancsközpont billentyűi (`ninsaba sessions`)

`↑`/`↓` (vagy `k`/`j`) mozgás · **Enter** megnyitás · **n** új munkamenet ·
**r** átnevezés · **d** kuka · **u** a legutóbb kukázott visszaállítása · **Tab** szűrő (összes / 24 óra / futó) · `/` keresés ·
**g** csoportosítás mappa szerint · **?** súgó · **q**/`Esc` kilépés.
A futó munkameneteket `● fut` jelöli (a futó folyamat `<pid>.json` fájljából).

## Config

`~/.config/ninsaba/config.json` (minden kulcs opcionális, az alapértékek beépítve;
a `base_url` és a `model` alapértéke üres — az első wizard írja be őket):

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

- **`permission_mode`** (`"ask"` / `"full"`): alapértéke NINCS — az első wizard megkérdezi;
  ha a configban hiányzik, a program interaktívan kérdez, nem-interaktív módban pedig
  leáll és kiírja, mit kell beállítani.
- **`context_window`** (token): ebből számolódik az előzmény plafonja (ablak × 0,6 × 3
  karakter); külön `history_max_chars` felülírja.
- **`prices`**: `{"input_per_m": …, "cached_per_m": …, "output_per_m": …}` (USD / 1M token)
  — csak mindhárom árral ad ~$ becslést.
- **`theme`**: `tokyo-night` (sötét) vagy `tokyo-night-day` (világos).

## Fájlok

- `~/.config/ninsaba/config.json` — beállítások (API kulcs NÉLKÜL)
- `~/.config/ninsaba/api_key` — az API kulcs (0600), ha fájlba kérted
- `~/.config/ninsaba/MEMORY.md` — kézi memória (a program sosem írja)
- `~/.config/ninsaba/MEMORY.auto.md` — önműködő megjegyzések
- `~/.local/share/ninsaba/sessions/` — munkamenet-naplók (JSONL) és `<pid>.json` futó-jelzők
- `~/.local/share/ninsaba/trash/` — a kukába tett munkamenetek
- `~/.local/share/ninsaba/history` — a bevitel előzménye
- `~/.local/share/ninsaba/bg/` — a háttérparancsok kimenete

## Fejlesztés

    python3 -m pytest -q tests/

A tesztek izoláltak: `NINSABA_CONFIG_DIR` / `NINSABA_DATA_DIR` (vagy `--config-dir`)
külön mappára mutat, a hálózatot a teszten belül, egy szálon futó mock szerver adja,
a PTY-teszt (`tests/test_pty.py`) valódi pty-n futtatja a CLI-t.

## Licenc és köszönet

MIT — lásd `LICENSE`.

A színek a **Tokyo Night** palettájából valók (MIT, © enkia,
https://github.com/tokyo-night/tokyo-night-vscode-theme). A felépítés a DeepSeek CLI, a
Claude Code és a Codex munkamenetének tanulságait követi (a munkamenet-központ ötlete a
Codexé); a program tiszta, önálló megvalósítás.
