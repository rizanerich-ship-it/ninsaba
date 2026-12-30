"""Konfiguráció, útvonalak, kulcs-kezelés.

Kulcs (API key) SOHA nem kerül a config.json-ba: csak az NINSABA_API_KEY
env-változóból, vagy a ~/.config/ninsaba/api_key fájlból (0600) olvasódik.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import i18n

APP_NAME = "ninsaba"

# A beviteli mező szövege és az elérhető nyelvek
SUPPORTED_LANGS = ("hu", "en")

# A modell kontextus-ablakának alapértéke (tokenben) — ha a felhasználó nem
# adta meg: ebből számolódik az előzmény plafonja.
DEFAULT_CONTEXT_WINDOW = 128_000

# Az előzmény plafonja a kontextus-ablak hányadában (tokenben, majd karakterben)
# — így egy 32k-s helyi modellnél sem csordul túl.
HISTORY_WINDOW_RATIO = 0.6
CHARS_PER_TOKEN = 3.0
DEFAULT_HISTORY_LOW_RATIO = 0.6

DEFAULT_MEMORY_MAX_BYTES = 16_384  # 16 KB

THEMES = ("tokyo-night", "tokyo-night-day")

# Az alapértelmezett értékek — FIGYELEM: a `permission_mode`-nak NINCS
# alapértéke. Ha a configban nincs, interaktívan kérdezünk; nem interaktív
# (nem TTY) módban a program leáll és kiírja, mit kell beállítani.
DEFAULTS: dict[str, Any] = {
    "name": "Ninsaba",
    "base_url": "",
    "model": "",
    "system": "",
    "temperature": 0.2,
    "max_tokens": 8192,
    "max_rounds": 300,
    "context_window": DEFAULT_CONTEXT_WINDOW,  # token; a history_plafon ebből számolódik
    "history_low_ratio": DEFAULT_HISTORY_LOW_RATIO,
    "memory_enabled": True,
    "auto_memory": True,
    "memory_file": "",  # üres = ~/.config/ninsaba/MEMORY.md
    "memory_max_bytes": DEFAULT_MEMORY_MAX_BYTES,
    "lang": "",  # üres = a gép nyelve
    "theme": "tokyo-night",
    "show_token_usage": True,
    "prices": {},  # {"input_per_m": ..., "cached_per_m": ..., "output_per_m": ...} — opcionális
    "stream_first_ms": 60_000,
    "stream_idle_ms": 90_000,
    "stream_max_retries": 5,
    "bash_timeout_sec": 120,
    "tool_output_max_chars": 40_000,
    "tool_repeat_limit": 3,
    "always_allow_tools": [],  # a /ask kapuban [m] = mindig választott toolok
}


def config_dir() -> Path:
    raw = os.environ.get("NINSABA_CONFIG_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".config" / APP_NAME


def data_dir() -> Path:
    raw = os.environ.get("NINSABA_DATA_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".local" / "share" / APP_NAME


def config_file() -> Path:
    return config_dir() / "config.json"


def key_file() -> Path:
    return config_dir() / "api_key"


def default_memory_file() -> Path:
    return config_dir() / "MEMORY.md"


def auto_memory_file() -> Path:
    return config_dir() / "MEMORY.auto.md"


def sessions_dir() -> Path:
    return data_dir() / "sessions"


def trash_dir() -> Path:
    return data_dir() / "trash"


def ensure_dirs() -> None:
    config_dir().mkdir(parents=True, exist_ok=True)
    sessions_dir().mkdir(parents=True, exist_ok=True)


def load_config() -> dict[str, Any]:
    """A config.json + az alapértelmezések összeolvasztva."""
    cfg: dict[str, Any] = json.loads(json.dumps(DEFAULTS))  # mély másolat
    path = config_file()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if v is not None})
        except (OSError, json.JSONDecodeError):
            pass
    # A kulcs sosem jöhet a configból — ha valaki kézzel beírta, eldobjuk
    cfg.pop("api_key", None)
    return cfg


def save_config_value(key: str, value: Any) -> bool:
    """Egy kulcs mentése a config.json-ba (a többit megtartva)."""
    ensure_dirs()
    path = config_file()
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                data = existing
        except (OSError, json.JSONDecodeError):
            data = {}
    data[key] = value
    data.pop("api_key", None)
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True
    except OSError:
        return False


def save_api_key(key: str) -> bool:
    """Az API-kulcs mentése a ~/.config/ninsaba/api_key fájlba (0600)."""
    ensure_dirs()
    path = key_file()
    fd = None
    try:
        # A módot az írás ELŐTT állítjuk (fchmod), hogy a kulcs ne legyen olvasható
        # — akkor sem, ha a fájl már lazább jogokkal létezett.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = None
            f.write(key.strip() + "\n")
        return True
    except OSError:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        return False


def resolve_api_key() -> str:
    """Kulcs: NINSABA_API_KEY env, vagy ~/.config/ninsaba/api_key (0600).

    A config.json NEM forrás (a kulcs oda sosem kerül).
    """
    key = os.environ.get("NINSABA_API_KEY", "").strip()
    if key:
        return key
    path = key_file()
    if path.is_file():
        try:
            lines = path.read_text(encoding="utf-8").strip().splitlines()
            return lines[0].strip() if lines else ""
        except OSError:
            return ""
    return ""


def resolve_api_key_source() -> str:
    """Honnan jön a kulcs: 'env', 'file', vagy '' (nincs)."""
    if os.environ.get("NINSABA_API_KEY", "").strip():
        return "env"
    if key_file().is_file() and resolve_api_key():
        return "file"
    return ""


# --- számolt / feloldott értékek -------------------------------------------

def _int(cfg: dict[str, Any], key: str, default: int, *, positive: bool = True) -> int:
    try:
        value = int(cfg.get(key))
    except (TypeError, ValueError):
        return default
    if positive and value <= 0:
        return default
    return value


def _float(cfg: dict[str, Any], key: str, default: float) -> float:
    try:
        return float(cfg.get(key))
    except (TypeError, ValueError):
        return default


def resolve_context_window(cfg: dict[str, Any]) -> int:
    return _int(cfg, "context_window", DEFAULT_CONTEXT_WINDOW)


def resolve_history_max_chars(cfg: dict[str, Any]) -> int:
    """Az előzmény plafonja karakterben.

    Ha a configban külön `history_max_chars` van megadva, azt használjuk;
    különben a `context_window`-ból számoljuk (ablak * 0.6 * 3 karakter).
    """
    raw = cfg.get("history_max_chars")
    if raw is not None:
        try:
            value = int(raw)
            return max(0, value)
        except (TypeError, ValueError):
            pass
    window = resolve_context_window(cfg)
    return int(window * HISTORY_WINDOW_RATIO * CHARS_PER_TOKEN)


def resolve_history_low_ratio(cfg: dict[str, Any]) -> float:
    value = _float(cfg, "history_low_ratio", DEFAULT_HISTORY_LOW_RATIO)
    return value if 0.0 < value < 1.0 else DEFAULT_HISTORY_LOW_RATIO


def resolve_memory_path(cfg: dict[str, Any]) -> Path:
    raw = str(cfg.get("memory_file") or "").strip()
    return Path(raw).expanduser().resolve() if raw else default_memory_file()


def resolve_memory_max_bytes(cfg: dict[str, Any]) -> int:
    return _int(cfg, "memory_max_bytes", DEFAULT_MEMORY_MAX_BYTES)


def resolve_permission_mode(cfg: dict[str, Any]) -> str:
    """'full' | 'ask' | '' (nincs beállítva → kérdezni / leállni kell)."""
    mode = str(cfg.get("permission_mode") or "").strip().lower()
    return mode if mode in ("full", "ask") else ""


def resolve_lang(cfg: dict[str, Any] | None = None) -> str:
    """A felület nyelve: config `lang` → a gép LANG/LC_ALL → 'en'."""
    cfg = cfg or {}
    lang = str(cfg.get("lang") or "").strip().lower()
    if lang in SUPPORTED_LANGS:
        return lang
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        raw = os.environ.get(var, "").strip().lower()
        if raw:
            base = raw.split(".")[0].split("_")[0]
            if base in SUPPORTED_LANGS:
                return base
            break
    return "en"


def _line_prefix(text: str) -> str:
    j = text.rfind("\n")
    return text[:j] if j != -1 else text


def _line_suffix(text: str) -> str:
    i = text.find("\n")
    return text[i + 1 :] if i != -1 else text


def truncate_memory(text: str, max_bytes: int, *, head_ratio: float = 0.25) -> tuple[str, int]:
    """A szöveget `max_bytes` alá szorítja: fej + farok marad, a közepe jelölve.

    Soreleji és UTF-8-biztos vágás. Visszaadja (szöveg, eldobott_bájtok).
    """
    data = text.encode("utf-8")
    total = len(data)
    if total <= max_bytes:
        return text, 0
    marker_tpl = i18n.t("config.mem_marker", n="{n}")
    budget = max_bytes - len(marker_tpl.format(n=total).encode("utf-8"))
    if budget <= 0:
        return "", total
    head_budget = int(budget * head_ratio)
    tail_budget = budget - head_budget
    head = _line_prefix(data[:head_budget].decode("utf-8", errors="ignore"))
    tail = _line_suffix(data[-tail_budget:].decode("utf-8", errors="ignore"))
    dropped = max(0, total - len(head.encode("utf-8")) - len(tail.encode("utf-8")))
    return head + marker_tpl.format(n=dropped) + tail, dropped


def truncate_memory_tail(text: str, max_bytes: int) -> tuple[str, int]:
    """Csak a FARKÁT tartja meg (a legfrissebb bejegyzések) — az auto-fájlhoz.

    A régi auto-bejegyzések esnek ki előbb. Soreleji és UTF-8-biztos vágás.
    Visszaad (szöveg, eldobott_bájtok).
    """
    data = text.encode("utf-8")
    total = len(data)
    if total <= max_bytes:
        return text, 0
    marker_tpl = i18n.t("config.mem_tail_marker", n="{n}")
    budget = max_bytes - len(marker_tpl.format(n=total).encode("utf-8"))
    if budget <= 0:
        return "", total
    tail = data[-budget:].decode("utf-8", errors="ignore")
    tail = _line_suffix(tail) if "\n" in tail else tail
    dropped = max(0, total - len(tail.encode("utf-8")))
    return marker_tpl.format(n=dropped) + tail, dropped


def load_text_file(path: Path, max_bytes: int, *, tail_only: bool = False) -> tuple[str, str | None]:
    """Egy szöveges fájl beolvasása a memóriához (hibafa: üres + figyelmeztetés)."""
    if not path.is_file():
        return "", None
    try:
        data = path.read_bytes()
    except OSError as e:
        return "", i18n.t("config.memory_unreadable", path=path, err=e)
    text = data.decode("utf-8", errors="replace")
    if tail_only:
        content, dropped = truncate_memory_tail(text, max_bytes)
    else:
        content, dropped = truncate_memory(text, max_bytes)
    warn = None
    if dropped:
        warn = i18n.t("config.memory_too_large", path=path, size=len(data), max_bytes=max_bytes, dropped=dropped)
    return content.strip(), warn


def load_memory_files(cfg: dict[str, Any]) -> tuple[str, list[str]]:
    """A kézi MEMORY.md és az önműködő MEMORY.auto.md beolvasása.

    A kettő együtt fér a `memory_max_bytes`-ba; a kézi fájl élvez elsőbbséget,
    az auto-bejegyzések a maradék helyre kerülnek. Visszaad (szöveg, figyelmeztetések).
    """
    if not cfg.get("memory_enabled", True):
        return "", []
    warnings: list[str] = []
    limit = resolve_memory_max_bytes(cfg)
    manual, w1 = load_text_file(resolve_memory_path(cfg), limit)
    if w1:
        warnings.append(w1)
    auto = ""
    if cfg.get("auto_memory", True):
        auto_path = auto_memory_file()
        header = i18n.t("config.auto_header")
        # a fejléc és a "manual + auto" közti "\n\n" is a keretbe számít
        overhead = len(header.encode("utf-8")) + (2 if manual else 0)
        remaining = limit - len(manual.encode("utf-8")) - overhead
        if remaining > 200 and auto_path.is_file():
            auto, w2 = load_text_file(auto_path, remaining, tail_only=True)
            if w2:
                warnings.append(w2)
    parts = []
    if manual:
        parts.append(manual)
    if auto:
        parts.append(header + auto)
    return "\n\n".join(parts).strip(), warnings
