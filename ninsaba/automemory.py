"""Önműködő, munkamenet-végi memória-kivonat (MEMORY.auto.md).

A működés:
  - kilépéskor (vagy a KöVETKEZŐ indításkor, ha akkor nem futott le) EGY hívás:
    a modell 0–5 rövid, tartós tényt javasol a beszélgetésből;
  - a beírás a PROGRAM dolga: ~/.config/ninsaba/MEMORY.auto.md (dátum + munkamenet);
  - a kézi MEMORY.md-hez SOHA nem nyúlunk;
  - titok-szűrő: kulcs/jelszó/token nem kerülhet a kivonatba;
  - ami már benne van, nem íródik be újra; a fájl a memória-keret alatt marad
    (a régebbi auto-bejegyzések esnek ki előbb).
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import api
from . import config as cfgmod
from . import i18n
from . import session as sessmod

MAX_FACTS_PER_SESSION = 5
MAX_SESSIONS_PER_RUN = 3
JOURNAL_CHARS = 12_000

EXTRACT_SYSTEM_PROMPT = (
    "You extract durable memory notes from a coding-assistant conversation.\n"
    "Write at most 5 short facts worth remembering in FUTURE sessions: the user's "
    "standing preferences, decisions, project facts, environment details, naming rules.\n"
    "Rules:\n"
    "- One fact per line, starting with '- '.\n"
    "- Only stable facts; never transient things (today's task progress, file line numbers, test counts).\n"
    "- NEVER include secrets: API keys, passwords, tokens, private key material. "
    "If the conversation contains one, do not write it.\n"
    "- Write the facts in the same language as the conversation.\n"
    "- If nothing is worth keeping, answer with the single word NONE.\n"
    "Output only the lines, nothing else."
)

_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{12,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(api[_-]?key|password|jelsz[oó]|passwd|secret|token)\b\s*[:=]\s*\S+"),
    re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}\b"),  # hosszú base64-szerű szemét
]


def state_file() -> Path:
    return cfgmod.data_dir() / "auto_memory_state.json"


def _load_state() -> dict[str, Any]:
    try:
        raw = json.loads(state_file().read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(state: dict[str, Any]) -> None:
    try:
        path = state_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def looks_like_secret(line: str) -> bool:
    return any(p.search(line) for p in _SECRET_PATTERNS)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def existing_facts(auto_path: Path) -> set[str]:
    if not auto_path.is_file():
        return set()
    try:
        lines = auto_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {_norm(l[2:]) for l in lines if l.startswith("- ") and len(l) > 2}


def parse_facts(text: str, *, limit: int = MAX_FACTS_PER_SESSION) -> list[str]:
    """A modell válaszából a '-' kezdetű sorok, megtisztítva és szűrve."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line.startswith("- "):
            continue
        fact = line[2:].strip()
        if not fact or len(fact) < 4 or len(fact) > 400:
            continue
        if fact.upper() == "NONE" or looks_like_secret(fact):
            continue
        key = _norm(fact)
        if key in seen:
            continue
        seen.add(key)
        out.append(fact)
        if len(out) >= limit:
            break
    return out


def conversation_text(session_id: str, max_chars: int = JOURNAL_CHARS) -> str:
    """A napló emberi szempontból releváns része: user üzenetek + asszisztens-szövegek."""
    _, messages = sessmod.read_journal(session_id)
    parts: list[str] = []
    for m in messages:
        role = m.get("role")
        content = m.get("content")
        if role == "user" and content:
            parts.append(f"USER: {content}")
        elif role == "assistant" and content:
            parts.append(f"ASSISTANT: {content}")
    text = "\n\n".join(parts)
    if len(text) > max_chars:
        text = text[-max_chars:]
    return text


def _eligible_sessions(state: dict[str, Any], exclude: set[str] | None = None) -> list[str]:
    done = state.get("done") or {}
    skip = exclude or set()
    out: list[str] = []
    for row in reversed(sessmod.list_sessions()):  # legrégebbi elöl: sorban dolgozzuk fel
        sid = row["session"]
        if sid in done or sid in skip:
            continue
        out.append(sid)
    return out


def extract_pending(
    cfg: dict[str, Any],
    api_key: str,
    *,
    stream_fn: Callable[..., api.ChatResult] | None = None,
    session_id: str | None = None,
    force: bool = False,
    exclude: set[str] | None = None,
    notify: Callable[[str], None] | None = None,
) -> list[str]:
    """A még ki nem vont munkamenetek kivonata (legfeljebb 3 / indulás).

    Visszaadja az újonnan beírt tényeket. Ha az API-hiba jön, a munkamenet
    nyitva marad → a következő indítás újrapróbálja.
    """
    if not cfg.get("memory_enabled", True) or not cfg.get("auto_memory", True):
        return []
    stream_fn = stream_fn or api.stream_chat
    state = _load_state()
    done = state.setdefault("done", {})
    if not force and not str(cfg.get("base_url") or "").strip():
        return []

    # Ha megadtak egy konkrét munkamenetet (pl. kilépéskor), csak azt nézzük.
    if session_id:
        candidates = [session_id] if session_id not in done else []
    else:
        candidates = _eligible_sessions(state, exclude)
    written: list[str] = []
    auto_path = cfgmod.auto_memory_file()
    known = existing_facts(auto_path)
    processed = 0

    for sid in candidates:
        if processed >= MAX_SESSIONS_PER_RUN and not session_id:
            break
        turns = sessmod.turns_in(sid)
        if turns == 0:
            done[sid] = {"ts": time.time(), "facts": 0, "note": "no turns"}
            continue
        text = conversation_text(sid)
        if not text.strip():
            done[sid] = {"ts": time.time(), "facts": 0, "note": "empty"}
            continue
        processed += 1
        try:
            res = stream_fn(
                api_key=api_key,
                base_url=str(cfg.get("base_url") or ""),
                model=str(cfg.get("model") or ""),
                messages=[
                    {"role": "system", "content": EXTRACT_SYSTEM_PROMPT},
                    {"role": "user", "content": text},
                ],
                temperature=0,
                max_tokens=600,
                first_timeout_ms=int(cfg.get("stream_first_ms") or 60_000),
                idle_timeout_ms=int(cfg.get("stream_idle_ms") or 90_000),
                max_retries=1,
                include_usage=False,
            )
            raw = res.text or ""
        except Exception as e:  # noqa: BLE001 — hálózati hiba: maradjon nyitva
            if notify:
                notify(i18n.t("auto.notify_error", err=type(e).__name__))
            continue
        facts = [f for f in parse_facts(raw) if _norm(f) not in known]
        if facts:
            _append_facts(auto_path, sid, facts, cfg)
            known.update(_norm(f) for f in facts)
            written.extend(facts)
        done[sid] = {"ts": time.time(), "facts": len(facts), "note": "".join(raw.split())[:40]}
    _save_state(state)
    return written


def _append_facts(auto_path: Path, session_id: str, facts: list[str], cfg: dict[str, Any]) -> None:
    """A tények beírása a MEMORY.auto.md-be (dátum + munkamenet fejjel)."""
    try:
        auto_path.parent.mkdir(parents=True, exist_ok=True)
        old = auto_path.read_text(encoding="utf-8") if auto_path.is_file() else ""
        stamp = datetime.now().strftime("%Y-%m-%d")
        header = "" if old.strip() else i18n.t("auto.header_written")
        block = f"\n## {stamp} · {session_id}\n" + "\n".join(f"- {f}" for f in facts) + "\n"
        text = (old.rstrip("\n") + "\n" if old.strip() else header) + block
        limit = cfgmod.resolve_memory_max_bytes(cfg)
        text, _ = cfgmod.truncate_memory_tail(text, limit)
        auto_path.write_text(text.lstrip("\n"), encoding="utf-8")
    except OSError:
        pass
