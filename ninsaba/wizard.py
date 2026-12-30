"""Első indításkori beállító (wizard) és a --init újrabeállítás."""
from __future__ import annotations

import getpass
import sys
from typing import Any, Callable

from . import config as cfgmod
from . import i18n
from .api import probe_models

InputFn = Callable[[str], str]


def is_interactive() -> bool:
    try:
        return sys.stdin.isatty()
    except Exception:  # noqa: BLE001
        return False


def _ask(prompt: str, input_fn: InputFn) -> str:
    try:
        return input_fn(prompt).strip()
    except EOFError:
        return ""


def _ask_key(prompt: str) -> str:
    """Kulcs bekérése — a begépelt szöveg nem jelenik meg."""
    try:
        return getpass.getpass(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        return ""


def _ask_permission(input_fn: InputFn, current: str = "") -> str:
    """Kötelező választás: i vagy t. Enterrel NEM lehet továbblépni."""
    print(i18n.t("wizard.permission"))
    print(i18n.t("wizard.permission_i"))
    print(i18n.t("wizard.permission_t"))
    while True:
        raw = _ask("> ", input_fn).lower()
        if raw in ("i", "ask"):
            return "ask"
        if raw in ("t", "full"):
            return "full"
        print(i18n.t("wizard.permission_invalid"))


def run_wizard(
    *,
    init: bool = False,
    input_fn: InputFn = input,
    key_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """A beállítás kérdéssor. Visszaadja a mentett config-részt.

    init=True esetén a meglévő értékeket felajánlja (Enter = marad).
    Az API kulcsot MINDIG a ~/.config/ninsaba/api_key fájlba írja (0600),
    a config.json-ba sosem.
    """
    key_fn = key_fn or _ask_key
    existing = cfgmod.load_config()

    print(i18n.t("wizard.title"))
    saved: dict[str, Any] = {}

    # 1. Asszisztens neve
    default_name = str(existing.get("name") or "Ninsaba")
    raw = _ask(i18n.t("wizard.name", default=default_name) + " ", input_fn)
    saved["name"] = raw or default_name

    # 2. API kulcs — OPCIONÁLIS (üres Enter = nincs kulcs, pl. helyi Ollama)
    # A getpass miatt gépelés közben semmi nem látszik → a bekérés UTÁN mindig
    # írunk egy visszajelzést (mentve hány karakter / marad a régi / nincs kulcs).
    key = ""
    key_saved = False
    env_set = bool(cfgmod.os.environ.get("NINSABA_API_KEY", "").strip())
    if env_set:
        print(i18n.t("wizard.key_env"))
    else:
        if init and cfgmod.resolve_api_key():
            print(i18n.t("wizard.key_keep"))
        key = key_fn(i18n.t("wizard.key_optional") + " ")
        if key:
            key_saved = cfgmod.save_api_key(key)
            if not key_saved:
                print(i18n.t("wizard.key_write_failed", file=cfgmod.key_file()), file=sys.stderr)
        if key_saved:
            print(i18n.t("wizard.key_saved", n=len(key), file=str(cfgmod.key_file())))
        elif cfgmod.resolve_api_key():
            print(i18n.t("wizard.key_kept", file=str(cfgmod.key_file())))
        else:
            print(i18n.t("wizard.key_none"))

    # 3. API cím — kötelező, a címhez NEM nyúlunk
    print(i18n.t("wizard.base_url_examples"))
    current_url = str(existing.get("base_url") or "")
    while True:
        raw = _ask(i18n.t("wizard.base_url") + " ", input_fn)
        base_url = raw or (current_url if init else "")
        if base_url:
            break
        print(i18n.t("wizard.base_url_required"))
    saved["base_url"] = base_url

    # Ha a kulcs a környezetben (NINSABA_API_KEY) vagy egy korábbi mentésben van,
    # a key itt üres — a /models próbának akkor is meg kell kapnia a kulcsot.
    probe_key = key or cfgmod.resolve_api_key() or ""
    ok, info = probe_models(base_url, probe_key)
    if ok:
        print(i18n.t("wizard.base_url_probe_ok", n=info))
    else:
        print(i18n.t("wizard.base_url_probe_fail", err=info))
        if not init:
            ans = _ask(i18n.t("wizard.base_url_probe_skip") + " ", input_fn).lower()
            if ans not in ("y", "yes", "i", "igen"):
                # nem folytatjuk a mentést; a hívó dönt (kilépés)
                raise WizardAborted(i18n.t("wizard.base_url_probe_fail", err=info))

    # 4. Modell neve — szabad szöveg, kötelező
    current_model = str(existing.get("model") or "")
    while True:
        raw = _ask(i18n.t("wizard.model") + " ", input_fn)
        model = raw or (current_model if init else "")
        if model:
            break
        print(i18n.t("wizard.model_required"))
    saved["model"] = model

    # 5. Engedély-kapu — kötelező választás (i/t), Enterrel nem lehet továbblépni
    saved["permission_mode"] = _ask_permission(
        input_fn, current=str(existing.get("permission_mode") or "")
    )

    # mentés a config.json-ba (kulcs nélkül)
    for k, v in saved.items():
        cfgmod.save_config_value(k, v)
    print(i18n.t("wizard.done", file=str(cfgmod.config_file())))
    return saved


class WizardAborted(Exception):
    """A felhasználó nem folytatta a wizardot (pl. rossz API cím után N)."""
