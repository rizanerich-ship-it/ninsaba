"""History budget: prune old tool outputs, drop old units, summarize old part.

The `messages` list is resent in full on every API call and never shrinks.
Above the budget, starting from the oldest:

  1. old TOOL outputs are replaced with a placeholder (the last `keep_tail_tools`
     outputs are kept in full; the current turn's user message is untouched);
  2. if still too big, whole old units (assistant + its tool replies) are dropped,
     strictly before the current turn.

The system message is never touched.
"""
from __future__ import annotations

from typing import Any

ROLE_SYSTEM = "system"
ROLE_TOOL = "tool"
ROLE_ASSISTANT = "assistant"

TOOL_PLACEHOLDER = "[old tool output removed to save space — run it again if you still need it]"

Message = dict[str, Any]


def message_size(msg: Message) -> int:
    """Egy üzenet hozzávetőleges súlya karakterben (a tool-hívások nevével együtt)."""
    size = len(msg.get("content") or "")
    for tc in msg.get("tool_calls") or ():
        fn = (tc or {}).get("function") or {}
        size += len(str(fn.get("name") or "")) + len(str(fn.get("arguments") or ""))
    return size


def history_size(messages: list[Message]) -> int:
    return sum(message_size(m) for m in messages)


def _units(messages: list[Message], end: int) -> list[tuple[int, int]]:
    """A [1, end) szakasz egységekre bontva: egy asszisztens-tool_call a hozzá
    tartozó tool-válaszokkal EGY egység (szétszedni nem szabad)."""
    units: list[tuple[int, int]] = []
    i = 1
    while i < end:
        msg = messages[i]
        if msg.get("role") == ROLE_ASSISTANT and msg.get("tool_calls"):
            j = i + 1
            while j < end and messages[j].get("role") == ROLE_TOOL:
                j += 1
            units.append((i, j))
            i = j
        else:
            units.append((i, i + 1))
            i += 1
    return units


def prune_history(
    messages: list[Message],
    max_chars: int,
    protect_from: int | None = None,
    keep_tail_tools: int = 1,
) -> tuple[int, int]:
    """A `messages` listát `max_chars` alá szorítja. Visszaad (felszabadított, eldobott_egység).

    Nincs hatása, ha `max_chars <= 0`, vagy ha a lista már belefér. A `[0]` (system)
    mindig érintetlen.

    `protect_from` a JELENLEGI kör első üzenetének indexe. Az 1. fázis (tool-kimenet →
    jelölő) ezen is túlnyúlik, de a legutolsó `keep_tail_tools` kimenetet meghagyja —
    így a körön belüli nagy kimenetek is összehúzódnak. A 2. fázis (egész egységek
    eldobása) szigorúan a `protect_from` előtt marad, tehát a kör user-üzenetét nem
    dobhatja el. `protect_from=None` = csak a system védett.
    """
    if max_chars <= 0 or len(messages) <= 1:
        return 0, 0
    before = history_size(messages)
    if before <= max_chars:
        return 0, 0

    start = len(messages) if protect_from is None else max(1, min(protect_from, len(messages)))
    total = before

    # 1. fázis: a régi tool-kimenetek jelölőre cserélése (legrégebbitől) — a jelenlegi
    # körre is kiterjed, kivéve a legutolsó `keep_tail_tools` kimenetet.
    tool_idx = [k for k in range(1, len(messages)) if messages[k].get("role") == ROLE_TOOL]
    keep = max(0, keep_tail_tools)
    protected = set(tool_idx[len(tool_idx) - keep :]) if keep else set()
    for k in tool_idx:
        if total <= max_chars:
            break
        if k in protected:
            continue
        msg = messages[k]
        content = msg.get("content") or ""
        if len(content) <= len(TOOL_PLACEHOLDER):
            continue
        total -= len(content) - len(TOOL_PLACEHOLDER)
        msg["content"] = TOOL_PLACEHOLDER

    # 2. fázis: ha még mindig sok, egész régi egységek eldobása (legrégebbitől),
    # SZIGORÚAN a jelenlegi kör előtt (a kör user-üzenete így sosem esik el).
    cut = 0
    dropped = 0
    for a, b in _units(messages, start):
        if total <= max_chars:
            break
        for k in range(a, b):
            total -= message_size(messages[k])
        cut = b
        dropped += 1
    if cut:
        del messages[1:cut]

    return before - total, dropped


# --- Összefoglaló-tömörítés (a Claude-minta szerint) -------------------------

SUMMARY_SYSTEM_PROMPT = (
    "TASK: write a short, structured SUMMARY of the EARLIER conversation part below. "
    "This summary replaces the old messages so the thread of the work stays intact.\n"
    "Include only what is needed for the work to continue. Use these sections, briefly:\n"
    "1. Primary request and intent\n"
    "2. Key technical terms / decisions\n"
    "3. Files and paths involved\n"
    "4. Errors and fixes\n"
    "5. Problems solved\n"
    "6. Important user requests (preferably verbatim)\n"
    "7. Open tasks\n"
    "8. Current work\n"
    "9. Next step\n"
    "Do not invent anything. If a section has no data, leave it briefly empty."
)

SUMMARY_HEADER = "[SUMMARY OF THE EARLIER CONVERSATION — compacted in place of the old messages]\n\n"
SUMMARY_FOOTER = "\n\n[/SUMMARY — the fresh messages continue verbatim from here]"


def render_for_summary(messages, per_message: int = 1500, per_tool: int = 600) -> str:
    """A messages szöveges, tömörített tükre — ezt kapja a modell összefoglalásra."""
    lines = []
    for msg in messages:
        role = msg.get("role")
        content = msg.get("content")
        if role == "tool":
            text = content if isinstance(content, str) else str(content or "")
            if len(text) > per_tool:
                text = text[:per_tool] + " …[omitted]"
            lines.append(f"[TOOL {msg.get('name') or msg.get('tool_call_id') or '?'}] {text}")
        elif role == "assistant":
            parts = []
            if isinstance(content, str) and content.strip():
                text = content.strip()
                if len(text) > per_message:
                    text = text[:per_message] + " …[omitted]"
                parts.append(text)
            for call in msg.get("tool_calls") or []:
                fn = call.get("function") or {}
                args = fn.get("arguments") or ""
                parts.append(f"(call: {fn.get('name', '?')} {str(args)[:200]})")
            lines.append("[ASSISTANT] " + " ".join(parts))
        else:
            text = content if isinstance(content, str) else str(content or "")
            if len(text) > per_message:
                text = text[:per_message] + " …[omitted]"
            lines.append(f"[{str(role or '?').upper()}] {text}")
    return "\n".join(lines)


def split_for_compaction(messages, keep_tail_chars: int, protect_from: int = 1) -> int:
    """A tömörítés vágási pontja: messages[:i] lesz összefoglalva, messages[i:] marad.

    - Soha nem nyúlunk a `protect_from`-tól (a jelenlegi kör) kezdődő részhez.
    - A `messages[i]` mindig egy felhasználói üzenet, így nem szakad szét egy
      asszisztens `tool_calls` és a hozzá tartozó tool-eredmények.
    - A megtartott farok a `keep_tail_chars` alatt marad.
    Visszaad: a vágási index (i); ha nincs mit tömöríteni, 1-et.
    """
    n = len(messages)
    limit = max(1, min(protect_from, n))
    i = limit
    size = 0
    while i > 1:
        size += message_size(messages[i - 1])
        if size > keep_tail_chars:
            break
        i -= 1
    while i < limit and messages[i].get("role") != "user":
        i += 1
    return i


def compact_history(messages, keep_tail_chars: int, protect_from: int, summarizer) -> int | None:
    """Az idős üzenetrészt egyetlen összefoglaló-üzenettel váltja ki.

    Visszaad: a vágási indexet, ha tömörített (a hívó ez alapján igazítja a kör-kezdetet);
    `None`, ha nem volt mit tenni vagy az összefoglaló nem sikerült (a hívó visszaeshet vágásra).
    """
    split = split_for_compaction(messages, keep_tail_chars, protect_from)
    if split <= 1 or split > len(messages):
        return None
    head = messages[1:split]
    if not head:
        return None
    try:
        summary = summarizer(render_for_summary(head))
    except Exception:
        return None
    if not summary or not summary.strip():
        return None
    block = SUMMARY_HEADER + summary.strip() + SUMMARY_FOOTER
    messages[1:split] = [{"role": "user", "content": block}]
    return split
