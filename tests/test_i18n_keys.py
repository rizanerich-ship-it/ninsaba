"""A kódban használt i18n kulcsok megléte a nyelvi fájlokban (statikus ellenőrzés)."""
from __future__ import annotations

import ast
import pathlib
import re
import string
from ninsaba import i18n

_PKG = pathlib.Path(i18n.__file__).resolve().parent
_KEYLIKE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$")
# fájlnevek, amik alakjukra kulcsnak látszanak (config.json, clip.exe)
_FILELIKE = (".json", ".exe", ".md", ".db", ".py", ".txt", ".toml")


def _used_keys() -> tuple[set[str], set[str]]:
    """(literális kulcsok, dinamikus előtagok) a ninsaba/*.py forrásból."""
    keys: set[str] = set()
    prefixes: set[str] = set()
    for path in sorted(_PKG.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "t"
                and node.args
            ):
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    keys.add(arg.value)
                elif isinstance(arg, ast.BinOp) and isinstance(arg.left, ast.Constant):
                    if isinstance(arg.left.value, str):
                        prefixes.add(arg.left.value)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                val = node.value
                if _KEYLIKE.match(val) and not val.endswith("_") and not val.endswith(_FILELIKE):
                    keys.add(val)
    return keys, prefixes


def test_every_used_key_exists_in_both_locales():
    en = i18n.load_lang("en")
    hu = i18n.load_lang("hu")
    keys, prefixes = _used_keys()
    # csak a valódi kulcs-előtagokat nézzük (a *.json / *.exe fájlnevek nem kulcsok)
    namespaces = {k.split(".", 1)[0] for k in en}
    keys = {k for k in keys if k.split(".", 1)[0] in namespaces}
    assert keys, "nem találtam kulcsot a forrásban"
    missing = sorted(k for k in keys if k not in en or k not in hu)
    assert not missing, f"hiányzó kulcs a nyelvi fájlokból: {missing}"
    for pre in prefixes:
        assert any(k.startswith(pre) for k in en), f"nincs kulcs ezzel az előtaggal: {pre}"


def test_dynamic_prefix_keys_exist():
    # sessions_ui.py: i18n.t("sessions.scope_" + self.scope)
    en = i18n.load_lang("en")
    for scope in ("all", "today", "running"):
        assert f"sessions.scope_{scope}" in en


def test_placeholders_match_between_langs():
    en = i18n.load_lang("en")
    hu = i18n.load_lang("hu")
    fmt = string.Formatter()

    def names(text: str) -> set[str]:
        return {f for _, f, _, _ in fmt.parse(text) if f}

    bad = {k: (names(en[k]), names(hu[k])) for k in en if names(en[k]) != names(hu[k])}
    assert not bad, f"eltérő helyőrzők: {bad}"
