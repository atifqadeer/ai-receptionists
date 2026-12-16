"""
Previous conversations with a phone number, across every call log:
inbound calls and dial-pad calls ("inbound_calls") and job / lead calls
("outbound_calls"). Used

- by the dashboard: the "Previous conversations" panel next to a live call
  and on the dial pad before dialling (GET /api/telephony/history)
- by the AI agent: a short summary added to its instructions, so it knows
  the person has spoken to us before (prompt_context)

Each log is read once per lookup (no per-call queries). Only calls with the
same number are returned, never anyone else's.
"""

import re
from datetime import datetime
from typing import Optional

from loguru import logger

from app.core import store

MATCH_DIGITS = 9         # numbers match on their last 9 digits (07700 900123 = +44 7700 900123)
MAX_LINES = 60           # transcript lines returned per call
LIVE = ("dialing", "ringing", "in_progress")


def number_key(number: str) -> str:
    """The digits a number is matched on; "" for anonymous. Extensions
    ("308") match exactly; phone numbers on their last 9 digits."""
    digits = re.sub(r"\D", "", str(number or ""))
    return digits[-MATCH_DIGITS:] if len(digits) >= 3 else ""


def _seconds(start: Optional[str], end: Optional[str]) -> int:
    try:
        a = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
        b = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
        return max(0, int((b - a).total_seconds()))
    except (TypeError, ValueError):
        return 0


def _summary(transcript: list, outcome: str, transfer: Optional[dict], voicemail: Optional[dict]) -> str:
    """One or two sentences: what they said first, how it ended."""
    parts = []
    first = next((t.get("text", "") for t in transcript if t.get("role") not in ("agent", "system")), "")
    if first:
        parts.append(f'They said: "{first[:160]}"')
    if voicemail and voicemail.get("left"):
        parts.append("A voicemail message was left.")
    if transfer:
        st = transfer.get("status")
        to = transfer.get("label") or transfer.get("to") or ""
        if st == "transferred":
            parts.append(f"Put through to {to or 'a live agent'}.")
        elif st == "callback":
            parts.append(f"Transfer failed ({transfer.get('reason', '')}); callback booked"
                         + (f" for {transfer['when']}" if transfer.get("when") else "") + ".")
        elif st == "message":
            parts.append("Transfer failed; they left a message.")
        elif st:
            parts.append(f"Transfer: {st.replace('_', ' ')}.")
    if outcome:
        parts.append(f"Outcome: {outcome.replace('_', ' ')}.")
    return " ".join(parts) or "No conversation."


def _from_call_log(c: dict) -> dict:
    transcript = [t for t in c.get("transcript") or [] if isinstance(t, dict)]
    return {
        "id": c.get("id"), "source": "inbound" if c.get("direction", "inbound") == "inbound" else "dial pad",
        "direction": c.get("direction", "inbound"), "number": c.get("caller_number") or "",
        "name": c.get("caller_name") or "", "agent_name": c.get("agent_name") or "",
        "started_at": c.get("started_at"), "answered_at": c.get("answered_at"), "ended_at": c.get("ended_at"),
        "duration": _seconds(c.get("answered_at"), c.get("ended_at")) if c.get("answered_at") else 0,
        "status": c.get("status") or "", "outcome": c.get("outcome") or "",
        "transfer": c.get("transfer"), "voicemail": c.get("voicemail"), "message": c.get("message") or "",
        "summary": _summary(transcript, c.get("outcome") or "", c.get("transfer"), c.get("voicemail")),
        "transcript": transcript[-MAX_LINES:], "notes": [],
    }


def _from_job_calls(c: dict) -> dict:
    a = c.get("applicant") or {}
    transcript = [{"role": "caller" if t.get("role") == "applicant" else t.get("role"), "text": t.get("text", ""),
                   **({"interrupted": True} if t.get("interrupted") else {})}
                  for t in c.get("transcript") or [] if isinstance(t, dict)]
    started = c.get("last_attempt_at") or c.get("answered_at") or c.get("created_at")
    title = (c.get("job") or {}).get("job_title") or ""
    return {
        "id": c.get("id"), "source": "lead call" if c.get("lead_campaign_id") else "job call",
        "direction": "outbound", "number": a.get("phone") or "",
        "name": " ".join(x for x in (a.get("first_name"), a.get("last_name")) if x),
        "agent_name": c.get("agent_name") or "", "job_title": title,
        "started_at": started, "answered_at": c.get("answered_at"), "ended_at": c.get("ended_at"),
        "duration": _seconds(c.get("answered_at"), c.get("ended_at")) if c.get("answered_at") else 0,
        "status": c.get("last_result") if c.get("status") == "queued" and c.get("last_result") else c.get("status") or "",
        "outcome": c.get("outcome") or "", "transfer": c.get("transfer"), "voicemail": c.get("voicemail"),
        "message": c.get("message") or "",
        "summary": (f"About the {title} role. " if title else "") +
                   _summary(transcript, c.get("outcome") or "", c.get("transfer"), c.get("voicemail")),
        "transcript": transcript[-MAX_LINES:],
        "notes": [{"at": n.get("at"), "kind": n.get("kind"), "text": n.get("applicant") or n.get("note") or ""}
                  for n in (c.get("notes") or [])[-10:] if isinstance(n, dict)],
    }


def for_number(number: str, exclude_id: str = "", limit: int = 10) -> list:
    """Earlier calls with `number`, newest first (the live call `exclude_id`
    and calls never answered with nothing said are left out)."""
    key = number_key(number)
    if not key:
        return []
    out = []
    for name, shape, phone in (("inbound_calls", _from_call_log, lambda c: c.get("caller_number")),
                               ("outbound_calls", _from_job_calls, lambda c: (c.get("applicant") or {}).get("phone"))):
        try:
            calls = store.load_list(name)
        except Exception as e:
            logger.warning(f"Call history: {name} not read ({e})")
            continue
        for c in calls:
            if c.get("id") == exclude_id or number_key(phone(c)) != key:
                continue
            item = shape(c)
            if item["status"] in ("queued",) and not item["transcript"]:
                continue                       # not dialled yet
            out.append(item)
    out.sort(key=lambda x: x.get("started_at") or "", reverse=True)
    return out[:limit]


def prompt_context(number: str, exclude_id: str = "", max_chars: int = 1800) -> str:
    """The AI agent's note on earlier conversations with this number ("" when none)."""
    try:
        calls = [c for c in for_number(number, exclude_id, limit=5) if c["status"] not in LIVE]
    except Exception as e:
        logger.warning(f"Call history for the prompt failed: {e}")
        return ""
    talked = [c for c in calls if c["transcript"] or c["voicemail"]]
    if not talked:
        return ""
    lines = []
    for c in talked:
        when = (c.get("started_at") or "")[:10]
        who = c.get("agent_name") or "the agent"
        said = " / ".join(f"{'Agent' if t['role'] == 'agent' else 'Them'}: {t['text'][:120]}"
                          for t in c["transcript"] if t.get("role") in ("agent", "caller"))[-500:]
        lines.append(f"- {when}, {c['direction']} {c['source']} with {who}: {c['summary']}"
                     + (f" Last words: {said}" if said else ""))
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars].rsplit("\n", 1)[0]
    return ("PREVIOUS CONVERSATIONS WITH THIS NUMBER (newest first; the same number, so most likely the same "
            "person: confirm their name before relying on it). Use this so they don't have to repeat themselves: "
            "acknowledge naturally that you've spoken before when it helps (\"I see we spoke on ...\"), follow up "
            "on what was agreed (a callback, a message, a role), and never read this list out or share it with "
            "anyone else:\n" + text)
