"""1. mérföldkő: config, api kulcs, nyelv, wizard tesztek."""
from __future__ import annotations

import json
import os
import stat

import pytest

from ninsaba import config as cfgmod
from ninsaba import i18n, wizard


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """Izolált config/data mappa (a valódi ~/.config/ninsaba érintetlen)."""
    monkeypatch.setenv("NINSABA_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("NINSABA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("NINSABA_API_KEY", raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    i18n.set_lang("en")
    yield tmp_path
    i18n.set_lang("en")


def test_defaults_have_no_permission_mode(home):
    cfg = cfgmod.load_config()
    assert "permission_mode" not in cfg
    assert cfgmod.resolve_permission_mode(cfg) == ""


def test_config_key_never_from_config_json(home):
    cfgmod.ensure_dirs()
    cfgmod.config_file().write_text(json.dumps({"api_key": "sk-csapda", "model": "x"}), encoding="utf-8")
    cfg = cfgmod.load_config()
    assert "api_key" not in cfg
    assert cfgmod.resolve_api_key() == ""


def test_api_key_env_wins_and_file_0600(home, monkeypatch):
    assert cfgmod.save_api_key("sk-fajl")
    mode = stat.S_IMODE(cfgmod.key_file().stat().st_mode)
    assert mode == 0o600
    assert cfgmod.resolve_api_key() == "sk-fajl"
    assert cfgmod.resolve_api_key_source() == "file"
    monkeypatch.setenv("NINSABA_API_KEY", "sk-env")
    assert cfgmod.resolve_api_key() == "sk-env"
    assert cfgmod.resolve_api_key_source() == "env"


def test_save_config_value_keeps_other_keys_and_strips_api_key(home):
    cfgmod.save_config_value("model", "m1")
    cfgmod.save_config_value("api_key", "sk-tilos")
    cfgmod.save_config_value("temperature", 0.5)
    data = json.loads(cfgmod.config_file().read_text(encoding="utf-8"))
    assert "api_key" not in data
    assert data["model"] == "m1" and data["temperature"] == 0.5


def test_lang_follows_env_and_override(home, monkeypatch):
    monkeypatch.setenv("LANG", "hu_HU.UTF-8")
    assert cfgmod.resolve_lang({}) == "hu"
    assert cfgmod.resolve_lang({"lang": "en"}) == "en"
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    assert cfgmod.resolve_lang({}) == "en"  # ismeretlen → angol
    monkeypatch.delenv("LANG", raising=False)
    monkeypatch.setenv("LC_ALL", "hu_HU.UTF-8")
    assert cfgmod.resolve_lang({}) == "hu"


def test_history_max_chars_computed_from_context_window(home):
    assert cfgmod.resolve_history_max_chars({}) == int(128_000 * 0.6 * 3.0)
    small = cfgmod.resolve_history_max_chars({"context_window": 32_000})
    assert small == int(32_000 * 0.6 * 3.0)
    assert small < int(128_000 * 0.6 * 3.0)
    assert cfgmod.resolve_history_max_chars({"context_window": 32_000, "history_max_chars": 5000}) == 5000


def test_locales_have_same_keys():
    en = i18n.load_lang("en")
    hu = i18n.load_lang("hu")
    assert set(en) == set(hu)
    assert all(v for v in en.values()) and all(v for v in hu.values())


def test_truncate_memory_keeps_head_and_tail_utf8():
    text = "fej sor\n" + ("középső sor\n" * 500) + "farok sor"
    out, dropped = cfgmod.truncate_memory(text, 600)
    assert dropped > 0
    assert len(out.encode("utf-8")) <= 600
    assert out.startswith("fej sor")
    assert out.endswith("farok sor")


def test_memory_files_manual_and_auto_share_limit(home):
    cfgmod.ensure_dirs()
    cfgmod.default_memory_file().write_text("kézi tény\n", encoding="utf-8")
    cfgmod.auto_memory_file().write_text("auto tény\n", encoding="utf-8")
    cfg = cfgmod.load_config()
    text, warns = cfgmod.load_memory_files(cfg)
    assert "kézi tény" in text and "auto tény" in text
    assert cfgmod.load_memory_files({"memory_enabled": False})[0] == ""
    assert cfgmod.load_memory_files({"memory_enabled": True, "auto_memory": False})[0] == "kézi tény"


class _FakeProbe:
    def __init__(self, ok=True, info="3"):
        self.ok, self.info = ok, info
        self.calls = []

    def __call__(self, base_url, key=""):
        self.calls.append((base_url, key))
        return self.ok, self.info


def _feed(answers):
    it = iter(answers)
    return lambda prompt="": next(it)


def test_wizard_requires_permission_choice_and_saves(home, monkeypatch, capsys):
    # name, base_url, model, permission (rossz → újra), key a key_fn-en
    input_fn = _feed(["", "https://example.test/v1", "m1", "", "x", "t"])
    key_calls = []
    def key_fn(prompt=""):
        key_calls.append(prompt)
        return "sk-titok"
    probe = _FakeProbe(True, "3")
    monkeypatch.setattr(wizard, "probe_models", probe)
    saved = wizard.run_wizard(input_fn=input_fn, key_fn=key_fn)
    assert saved == {
        "name": "Ninsaba",
        "base_url": "https://example.test/v1",
        "model": "m1",
        "permission_mode": "full",
    }
    out = capsys.readouterr().out
    assert "i or t" in out  # az üres Enter és az 'x' után újrakérdezett
    cfg = cfgmod.load_config()
    assert cfg["permission_mode"] == "full"
    assert cfg["base_url"] == "https://example.test/v1"
    # a kulcs a fájlba került, a config.json-ba NEM
    assert cfgmod.resolve_api_key() == "sk-titok"
    assert "sk-titok" not in cfgmod.config_file().read_text(encoding="utf-8")
    assert probe.calls == [("https://example.test/v1", "sk-titok")]


def test_wizard_url_not_modified_and_probe_uses_it(home, monkeypatch):
    input_fn = _feed(["Nev", "https://api.example/v1", "m", "i"])
    probe = _FakeProbe(True, "1")
    monkeypatch.setattr(wizard, "probe_models", probe)
    saved = wizard.run_wizard(input_fn=input_fn, key_fn=lambda p="": "k")
    assert saved["base_url"] == "https://api.example/v1"
    assert saved["permission_mode"] == "ask"
    assert probe.calls[0][0] == "https://api.example/v1"


def test_wizard_failed_probe_can_abort(home, monkeypatch):
    input_fn = _feed(["Nev", "http://rossz.test", "", "m"])  # 'N' a folytatás kérdésre? üres = nem
    probe = _FakeProbe(False, "HTTP 404")
    monkeypatch.setattr(wizard, "probe_models", probe)
    with pytest.raises(wizard.WizardAborted):
        wizard.run_wizard(input_fn=input_fn, key_fn=lambda p="": "k")
    assert not cfgmod.config_file().exists()


def test_probe_models_ok_and_http_error(monkeypatch):
    from ninsaba import api

    class _Resp:
        status = 200
        def read(self, n):
            return b'{"data":[{"id":"a"},{"id":"b"}]}'
        def __enter__(self): return self
        def __exit__(self, *a): return False

    seen = {}
    def fake_urlopen(req, timeout=0):
        seen["url"] = req.full_url
        seen["auth"] = req.get_header("Authorization")
        return _Resp()
    monkeypatch.setattr(api.urllib.request, "urlopen", fake_urlopen)
    ok, info = api.probe_models("https://api.deepseek.com", "sk-x")
    assert ok is True and info == "2"
    assert seen["url"] == "https://api.deepseek.com/models"
    assert seen["auth"] == "Bearer sk-x"

    import urllib.error
    def err_urlopen(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 402, "Payment required", {}, None)
    monkeypatch.setattr(api.urllib.request, "urlopen", err_urlopen)
    ok, info = api.probe_models("https://api.deepseek.com", "sk-x")
    assert ok is False and "402" in info


def test_wizard_allows_empty_key(home, monkeypatch):
    # név "", base_url, próba-folytatás y, modell, kapu t — a kulcs üres
    input_fn = _feed(["", "http://localhost:11434/v1", "y", "llama3", "t"])
    probe = _FakeProbe(False, "nem érhető el")
    monkeypatch.setattr(wizard, "probe_models", probe)
    saved = wizard.run_wizard(input_fn=input_fn, key_fn=lambda p="": "")
    assert saved["base_url"] == "http://localhost:11434/v1"
    assert not cfgmod.key_file().exists()
    assert probe.calls[0][1] == ""


def test_wizard_probe_gets_env_key(home, monkeypatch):
    # NINSABA_API_KEY a környezetben: a kulcsot nem kérdezi, de a /models próbának
    # meg kell kapnia (különben 401 — élő próbában mért hiba).
    monkeypatch.setenv("NINSABA_API_KEY", "sk-env-titok")
    input_fn = _feed(["Nev", "https://api.example/v1", "m", "i"])

    def key_fn(prompt=""):
        raise AssertionError("env kulcs mellett nem kérdezhet kulcsot")

    probe = _FakeProbe(True, "2")
    monkeypatch.setattr(wizard, "probe_models", probe)
    saved = wizard.run_wizard(input_fn=input_fn, key_fn=key_fn)
    assert saved["base_url"] == "https://api.example/v1"
    assert probe.calls == [("https://api.example/v1", "sk-env-titok")]
    assert not cfgmod.key_file().exists()


def test_wizard_probe_gets_saved_key_on_init(home, monkeypatch):
    # --init: a fájlban lévő kulcs marad (Enter), a próba akkor is megkapja.
    cfgmod.ensure_dirs()
    cfgmod.save_api_key("sk-fajl-titok")
    input_fn = _feed(["Nev", "https://api.example/v1", "m", "i"])
    probe = _FakeProbe(True, "1")
    monkeypatch.setattr(wizard, "probe_models", probe)
    wizard.run_wizard(init=True, input_fn=input_fn, key_fn=lambda p="": "")
    assert probe.calls == [("https://api.example/v1", "sk-fajl-titok")]


def test_wizard_key_feedback_saved(home, monkeypatch, capsys):
    # A getpass miatt gépelés közben semmi nem látszik → a bekérés UTÁN
    # visszajelzés kell, hogy a kulcs elmentődött (a kulcs ÉRTÉKE nélkül).
    input_fn = _feed(["Nev", "https://api.example/v1", "m", "i"])
    monkeypatch.setattr(wizard, "probe_models", _FakeProbe(True, "1"))
    wizard.run_wizard(input_fn=input_fn, key_fn=lambda p="": "sk-titok")
    out = capsys.readouterr().out
    assert "API key saved (8 chars)" in out
    assert "sk-titok" not in out


def test_wizard_key_feedback_kept(home, monkeypatch, capsys):
    # Enter a kulcs-kérdésnél, de a fájlban már van kulcs → jelezze, hogy marad.
    cfgmod.ensure_dirs()
    cfgmod.save_api_key("sk-fajl-titok")
    input_fn = _feed(["Nev", "https://api.example/v1", "m", "i"])
    monkeypatch.setattr(wizard, "probe_models", _FakeProbe(True, "1"))
    wizard.run_wizard(input_fn=input_fn, key_fn=lambda p="": "")
    out = capsys.readouterr().out
    assert "keeping the previously saved key" in out
    assert "sk-fajl-titok" not in out


def test_wizard_key_feedback_none(home, monkeypatch, capsys):
    input_fn = _feed(["", "http://localhost:11434/v1", "y", "llama3", "t"])
    monkeypatch.setattr(wizard, "probe_models", _FakeProbe(False, "nem érhető el"))
    wizard.run_wizard(input_fn=input_fn, key_fn=lambda p="": "")
    out = capsys.readouterr().out
    assert "No API key given" in out


def test_wizard_key_feedback_save_failure(home, monkeypatch, capsys):
    # Ha az írás elhasal, NEM mondhatja, hogy elmentve — csak a hibát.
    monkeypatch.setattr(cfgmod, "save_api_key", lambda k: False)
    input_fn = _feed(["", "http://localhost:11434/v1", "y", "llama3", "t"])
    monkeypatch.setattr(wizard, "probe_models", _FakeProbe(False, "nem érhető el"))
    wizard.run_wizard(input_fn=input_fn, key_fn=lambda p="": "sk-titok")
    captured = capsys.readouterr()
    assert "API key saved" not in captured.out
    assert "[!]" in captured.err
    assert not cfgmod.key_file().exists()


def test_save_api_key_fixes_loose_permissions(home):
    cfgmod.ensure_dirs()
    cfgmod.key_file().write_text("old\n", encoding="utf-8")
    os.chmod(cfgmod.key_file(), 0o644)
    assert cfgmod.save_api_key("new-key")
    assert stat.S_IMODE(cfgmod.key_file().stat().st_mode) == 0o600
    assert cfgmod.resolve_api_key() == "new-key"


def test_auto_memory_keeps_newest_tail_only(home):
    cfgmod.ensure_dirs()
    lines = []
    for i in range(400):
        lines.append(f"- regi auto teny {i}: " + "x" * 40)
    lines.append("- LEGUJABB TÉNY")
    cfgmod.auto_memory_file().write_text("\n".join(lines) + "\n", encoding="utf-8")
    cfg = cfgmod.load_config()
    cfg["memory_enabled"] = True
    text, warns = cfgmod.load_memory_files(cfg)
    assert "LEGUJABB TÉNY" in text
    assert "regi auto teny 0:" not in text  # a legrégebbi kiesett
    assert len(text.encode("utf-8")) <= cfgmod.resolve_memory_max_bytes(cfg)
    assert warns


def test_wizard_survives_schemeless_base_url(home, monkeypatch):
    """http:// nélküli cím: a próba nem száll el ValueError-ral, a wizard kérdez."""
    def boom(*a, **k):
        raise AssertionError("urlopen nem hívható sémás cím nélkül")

    from ninsaba import api

    monkeypatch.setattr(api.urllib.request, "urlopen", boom)
    # a próba elbukik → a wizard megkérdezi: folytatjuk? (n) → WizardAborted, nem ValueError
    input_fn = _feed(["", "api.openai.com/v1", "n"])
    with pytest.raises(wizard.WizardAborted):
        wizard.run_wizard(input_fn=input_fn, key_fn=lambda p="": "sk-titok")
    # ugyanaz „y"-nal: a mentés végigfut, a cím marad, ahogy beírták
    input_fn = _feed(["", "api.openai.com/v1", "y", "m1", "t"])
    saved = wizard.run_wizard(input_fn=input_fn, key_fn=lambda p="": "sk-titok")
    assert saved["base_url"] == "api.openai.com/v1"
