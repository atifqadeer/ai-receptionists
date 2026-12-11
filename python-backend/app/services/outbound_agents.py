"""
Settings > Agent > Agents Setup: several named AI agents for job calls, each with
its own daily call limit and calling hours, and the live-agent extensions
an interested applicant is transferred to.

  agent       the name the applicant hears ("this is Sarah from ..."),
              on/off, at most `daily_limit` calls a day (0 = no limit),
              only between `hours_start` and `hours_end` on `days`.
              The dialer takes the agents in turn, skipping any that are
              off, outside their hours or at their limit. With no agent
              set up, the name from Agent Setup is used as before.
  extension   a live agent's PBX extension (e.g. 201) or phone number:
              label, on/off, at most `daily_limit` transfers a day,
              office hours and days. One extension: always that one.
              Several: taken in turn, skipping full / closed / busy ones.
              A transfer the PBX reports busy or unanswered moves on to the
              next extension, and that extension counts as busy for a few
              minutes. All busy: the agent offers the applicant a callback
              and asks when suits them (Follow-ups page).
  choosing    job calls and the dial pad may name an agent; otherwise the
              agents take turns (pick_agent).
  referral    an applicant who is not interested is offered `amount`
              pounds for referring someone; the friend's name and number
              go on the Referrals list and, with `queue_calls`, are queued
              as a new job call for the same job (Do Not Call and Call
              Rules still apply).

MySQL documents: "outbound_agents" (the setup), "outbound_agent_counts"
(today's calls per agent and transfers per extension), "referrals".
"""

import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from loguru import logger

from app.core import store

_DOC = "outbound_agents"
_COUNTS = "outbound_agent_counts"
_REFERRALS = "referrals"
_lock = threading.Lock()

DEFAULT_AGENT = {"name": "", "enabled": True, "daily_limit": 50, "hours_start": "09:00", "hours_end": "19:00",
                 "days": [0, 1, 2, 3, 4], "busy_minutes": 0, "transfer_on_interest": True, "extensions": []}
BUSY_RETRY_MINUTES = 3       # an extension the PBX reported busy / unanswered is skipped this long
DEFAULT_EXTENSION = {"label": "", "target": "", "enabled": True, "daily_limit": 20, "hours_start": "09:00",
                     "hours_end": "17:30", "days": [0, 1, 2, 3, 4]}
# What the agent says to make the referral offer: {company} and {amount}
# are filled in. Editable in Settings > Agent > Referral Offer.
DEFAULT_REFERRAL_MESSAGE = ("{company} offers {amount} for every person you refer to us. Do you know anyone, "
                            "a friend, family member or colleague, who might be looking for work?")
# What the agent leaves on an answering machine: {name}, {agent},
# {company} and {job} are filled in. Settings > Agent > Voicemail.
DEFAULT_VOICEMAIL_MESSAGE = ("Hello {name}, this is {agent} from {company}. Sorry we missed you. We'll try you "
                             "again later, or you can call us back on this number. Thank you, goodbye.")
DEFAULTS = {"agents": [], "referral": {"enabled": False, "amount": 50, "queue_calls": True,
                                       "message": DEFAULT_REFERRAL_MESSAGE},
            "voicemail": {"enabled": True, "message": DEFAULT_VOICEMAIL_MESSAGE}}

_HM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


# ---- setup ----

def _tz() -> ZoneInfo:
    from app.services import telephony
    try:
        return ZoneInfo(telephony.load_settings().get("timezone") or "Europe/London")
    except Exception:
        return ZoneInfo("Europe/London")


def _now_local() -> datetime:
    return datetime.now(_tz())


def _clean_hours(src: dict, base: dict) -> dict:
    out = {}
    for k in ("hours_start", "hours_end"):
        v = str(src.get(k) or base[k]).strip()
        if not _HM.match(v):
            raise ValueError(f"'{v}' is not a time like 09:00")
        out[k] = v
    if out["hours_start"] >= out["hours_end"]:
        raise ValueError(f"the hours {out['hours_start']}-{out['hours_end']} end before they start")
    days = src.get("days", base["days"])
    if not isinstance(days, list) or not all(isinstance(d, int) and 0 <= d <= 6 for d in days):
        raise ValueError("days must be numbers 0 (Monday) to 6 (Sunday)")
    out["days"] = sorted(set(days))
    return out


def _limit(v, what: str) -> int:
    try:
        n = int(v or 0)
    except (TypeError, ValueError):
        raise ValueError(f"the {what} must be a whole number")
    if not 0 <= n <= 10000:
        raise ValueError(f"the {what} must be between 0 and 10000")
    return n


def _clean_extension(src: dict) -> dict:
    target = re.sub(r"[\s\-()]", "", str(src.get("target") or ""))
    if not re.fullmatch(r"\+?\d{2,15}", target):
        raise ValueError(f"'{src.get('target') or ''}' is not an extension or phone number")
    label = str(src.get("label") or "").strip()[:60] or f"Extension {target}"
    return {"id": str(src.get("id") or uuid.uuid4().hex[:10]), "label": label, "target": target,
            "enabled": bool(src.get("enabled", True)),
            "daily_limit": _limit(src.get("daily_limit", DEFAULT_EXTENSION["daily_limit"]), "transfer limit"),
            **_clean_hours(src, DEFAULT_EXTENSION)}


def _clean_agent(src: dict) -> dict:
    name = re.sub(r"\s+", " ", str(src.get("name") or "")).strip()[:40]
    if not name:
        raise ValueError("every agent needs a name")
    exts = src.get("extensions") or []
    if not isinstance(exts, list):
        raise ValueError("extensions must be a list")
    return {"id": str(src.get("id") or uuid.uuid4().hex[:10]), "name": name, "enabled": bool(src.get("enabled", True)),
            "is_default": bool(src.get("is_default")),
            "daily_limit": _limit(src.get("daily_limit", DEFAULT_AGENT["daily_limit"]), "daily call limit"),
            "busy_minutes": min(_limit(src.get("busy_minutes", 0), "busy time"), 240),
            "transfer_on_interest": bool(src.get("transfer_on_interest", True)),
            **_clean_hours(src, DEFAULT_AGENT), "extensions": [_clean_extension(e) for e in exts],
            "company_hours": _uses_company_hours(src)}


def _company_window() -> dict:
    """Settings > Calling > Outbound Calling: the company's calling hours and days."""
    from app.services import telephony
    s = telephony.load_settings()
    return {"hours_start": s.get("calling_hours_start") or "00:00", "hours_end": s.get("calling_hours_end") or "23:59",
            "days": s.get("calling_days") or [0, 1, 2, 3, 4]}


def _uses_company_hours(a: dict) -> bool:
    """company_hours: the agent calls whenever the company calling hours allow
    (no hours of its own). Agents saved before this option: on when their own
    hours cover the company's anyway (so nothing changes for them)."""
    if "company_hours" in a:
        return bool(a["company_hours"])
    try:
        w = _company_window()
        return (str(a.get("hours_start") or "00:00") <= w["hours_start"] and
                str(a.get("hours_end") or "23:59") >= w["hours_end"] and set(w["days"]) <= set(a.get("days") or []))
    except Exception:
        return True


# The default agent: always there and first in the list, can't be removed
# or switched off. Make Outbound Call uses it unless another is chosen, and
# its name is the agent name everywhere else (inbound calls, the chat).
DEFAULT_AGENT_HOURS = {"daily_limit": 0, "hours_start": "00:00", "hours_end": "23:59", "days": list(range(7))}


def _default_name() -> str:
    try:
        return str((store.get_doc("agent_config") or {}).get("agent_name") or "").strip()[:40] or "Assistant"
    except Exception:
        return "Assistant"


def _with_default(agents: list) -> tuple:
    """(agents with exactly one default agent, first; changed?)."""
    agents = [dict(a) for a in agents]
    default = next((a for a in agents if a.get("is_default")), None)
    changed = False
    if default is None:
        default = {**DEFAULT_AGENT, **DEFAULT_AGENT_HOURS, "id": uuid.uuid4().hex[:10], "name": _default_name(),
                   "extensions": [], "is_default": True}
        changed = True
    for a in agents:
        if a is not default:
            changed = changed or bool(a.get("is_default"))
            a["is_default"] = False
    if not default.get("enabled", True):
        default["enabled"] = True
        changed = True
    ordered = [default] + [a for a in agents if a is not default]
    return ordered, changed or ordered != agents


def get() -> dict:
    doc = store.get_doc(_DOC) or {}
    ref = {**DEFAULTS["referral"], **(doc.get("referral") or {})}
    vm = {**DEFAULTS["voicemail"], **(doc.get("voicemail") or {})}
    agents, changed = _with_default(list(doc.get("agents") or []))
    for a in agents:
        a.setdefault("company_hours", _uses_company_hours(a))
    if changed:
        with _lock:
            store.put_doc(_DOC, {**doc, "agents": agents, "referral": ref})
    return {"agents": agents, "referral": ref, "voicemail": vm}


def default_agent() -> dict:
    return get()["agents"][0]


def save(data: dict) -> dict:
    agents = data.get("agents") or []
    if not isinstance(agents, list):
        raise ValueError("agents must be a list")
    current = default_agent()
    if not any(str(a.get("id") or "") == current["id"] for a in agents if isinstance(a, dict)):
        raise ValueError(f"{current['name']} is the default agent and can't be removed")
    # Only the stored default stays the default, whatever the page sent.
    agents = [{**a, "is_default": str(a.get("id") or "") == current["id"]} for a in agents]
    cleaned, _ = _with_default([_clean_agent(a) for a in agents])
    ref = {**DEFAULTS["referral"], **(data.get("referral") or {})}
    try:
        amount = round(float(ref.get("amount") or 0), 2)
    except (TypeError, ValueError):
        raise ValueError("the referral amount must be a number")
    if not 0 <= amount <= 100000:
        raise ValueError("the referral amount must be between 0 and 100000")
    message = re.sub(r"\s+", " ", str(ref.get("message") or "")).strip()[:600] or DEFAULT_REFERRAL_MESSAGE
    vm = {**DEFAULTS["voicemail"], **(data.get("voicemail") or {})}
    vm_text = re.sub(r"\s+", " ", str(vm.get("message") or "")).strip()[:600] or DEFAULT_VOICEMAIL_MESSAGE
    doc = {"agents": cleaned, "referral": {"enabled": bool(ref.get("enabled")), "amount": amount,
                                            "queue_calls": bool(ref.get("queue_calls", True)),
                                            "message": message},
           "voicemail": {"enabled": bool(vm.get("enabled", True)), "message": vm_text}}
    with _lock:
        store.put_doc(_DOC, doc)
    return doc


def find_agent(agent_id: str) -> Optional[dict]:
    return next((a for a in get()["agents"] if a["id"] == agent_id), None)


# ---- today's counts ----

def _counts() -> dict:
    today = _now_local().date().isoformat()
    c = store.get_doc(_COUNTS) or {}
    if c.get("date") != today:
        c = {"date": today, "agents": {}, "extensions": {}, "next_agent": c.get("next_agent", 0),
             "next_extension": c.get("next_extension", {}), "busy": c.get("busy", {})}
    c.setdefault("busy", {})
    return c


def _busy_until(c: dict, ext_id: str, now: datetime) -> Optional[datetime]:
    """When a busy extension is free again (None: not busy)."""
    until = (c.get("busy") or {}).get(ext_id)
    if not until:
        return None
    try:
        t = datetime.fromisoformat(until).astimezone(now.tzinfo)
    except ValueError:
        return None
    return t if t > now else None


def _ext_why(e: dict, c: dict, now: datetime) -> str:
    why = why_unavailable(e, int(c["extensions"].get(e["id"], 0)), now)
    if why:
        return why
    busy = _busy_until(c, e["id"], now)
    return f"busy until {busy.strftime('%H:%M')}" if busy else ""


def mark_busy(ext_id: str, minutes: float) -> None:
    """Skip this extension for `minutes` (it is on a call, or the PBX said busy)."""
    if minutes <= 0:
        return
    from datetime import timedelta
    with _lock:
        c = _counts()
        c["busy"][ext_id] = (_now_local() + timedelta(minutes=minutes)).isoformat()
        store.put_doc(_COUNTS, c)


def mark_free(ext_id: str) -> None:
    with _lock:
        c = _counts()
        if c["busy"].pop(ext_id, None):
            store.put_doc(_COUNTS, c)


def counts() -> dict:
    with _lock:
        return _counts()


def _open(item: dict, now: datetime) -> bool:
    return now.weekday() in item.get("days", []) and item["hours_start"] <= now.strftime("%H:%M") < item["hours_end"]


def why_unavailable(item: dict, used: int, now: Optional[datetime] = None, by_hand: bool = False) -> str:
    """"" when the agent / extension can take a call now, else why not.
    by_hand: a dial-pad call, never limited by the company calling hours."""
    now = now or _now_local()
    if not item.get("enabled", True):
        return "switched off"
    if item.get("company_hours"):
        if not by_hand:
            from app.services import telephony
            if not telephony.within_calling_hours(telephony.load_settings(), now):
                w = _company_window()
                return f"outside the company calling hours ({w['hours_start']}-{w['hours_end']})"
    elif not _open(item, now):
        return f"outside its hours ({item['hours_start']}-{item['hours_end']})"
    if item.get("daily_limit") and used >= item["daily_limit"]:
        return f"daily limit of {item['daily_limit']} reached"
    return ""


def pick_agent(agent_id: str = "", by_hand: bool = False) -> tuple:
    """(agent, "") for the next call, taking the agents in turn and counting
    the call; (None, why) when agents exist but none may call now; (None, "")
    when no agents are set up (use the Agent Setup name).
    `agent_id`: this agent only (chosen on Outbound Job Calls or the dial pad)."""
    agents = get()["agents"]
    if not agents:
        return None, ""
    now = _now_local()
    if agent_id:
        a = next((x for x in agents if x["id"] == agent_id), None)
        if not a:
            return None, "The chosen outbound agent no longer exists (Settings › Agent › Agents Setup)"
        with _lock:
            c = _counts()
            why = why_unavailable(a, int(c["agents"].get(a["id"], 0)), now, by_hand)
            if why:
                return None, f"{a['name']} can't call now: {why}"
            c["agents"][a["id"]] = int(c["agents"].get(a["id"], 0)) + 1
            store.put_doc(_COUNTS, c)
        return a, ""
    with _lock:
        c = _counts()
        start = int(c.get("next_agent") or 0)
        reasons = []
        for i in range(len(agents)):
            a = agents[(start + i) % len(agents)]
            why = why_unavailable(a, int(c["agents"].get(a["id"], 0)), now)
            if why:
                reasons.append(f"{a['name']}: {why}")
                continue
            c["agents"][a["id"]] = int(c["agents"].get(a["id"], 0)) + 1
            c["next_agent"] = (start + i + 1) % len(agents)
            store.put_doc(_COUNTS, c)
            return a, ""
    return None, "No outbound agent can call now (" + "; ".join(reasons) + ")"


def available_extensions(agent: Optional[dict]) -> list:
    """The agent's extensions that may take a transfer now."""
    if not agent:
        return []
    now = _now_local()
    with _lock:
        c = _counts()
    return [e for e in agent.get("extensions", []) if not _ext_why(e, c, now)]


def take_extension(agent: Optional[dict], skip: tuple = (), prefer: str = "") -> Optional[dict]:
    """The next free extension of `agent` (in turn), counting the transfer;
    None when none is free. `skip`: extension ids already tried on this call.
    `prefer`: this extension, if it is free (a person chose it)."""
    if not agent:
        return None
    exts = agent.get("extensions", [])
    if not exts:
        return None
    now = _now_local()
    with _lock:
        c = _counts()
        start = int((c.get("next_extension") or {}).get(agent["id"], 0))
        chosen = next((e for e in exts if e["id"] == prefer and e["id"] not in skip and not _ext_why(e, c, now)), None)
        if chosen:
            c["extensions"][chosen["id"]] = int(c["extensions"].get(chosen["id"], 0)) + 1
            store.put_doc(_COUNTS, c)
            return chosen
        for i in range(len(exts)):
            e = exts[(start + i) % len(exts)]
            if e["id"] in skip or _ext_why(e, c, now):
                continue
            c["extensions"][e["id"]] = int(c["extensions"].get(e["id"], 0)) + 1
            c.setdefault("next_extension", {})[agent["id"]] = (start + i + 1) % len(exts)
            store.put_doc(_COUNTS, c)
            return e
    return None


def give_back_extension(ext_id: str) -> None:
    """A transfer that didn't go through doesn't count against the limit."""
    with _lock:
        c = _counts()
        if c["extensions"].get(ext_id):
            c["extensions"][ext_id] -= 1
            store.put_doc(_COUNTS, c)


def status() -> list:
    """Each agent and extension with today's count and whether it's free now."""
    now = _now_local()
    with _lock:
        c = _counts()
    out = []
    for a in get()["agents"]:
        used = int(c["agents"].get(a["id"], 0))
        exts = [{"id": e["id"], "label": e["label"], "used": int(c["extensions"].get(e["id"], 0)),
                 "limit": e["daily_limit"],
                 "unavailable": _ext_why(e, c, now)}
                for e in a.get("extensions", [])]
        out.append({"id": a["id"], "name": a["name"], "is_default": bool(a.get("is_default")),
                    "used": used, "limit": a["daily_limit"],
                    "unavailable": why_unavailable(a, used, now), "extensions": exts})
    return out


def choices() -> list:
    """The agents a person can choose on Outbound Job Calls and the dial pad,
    with their live-agent extensions (for the dial pad's Transfer button)."""
    targets = {e["id"]: e["target"] for a in get()["agents"] for e in a.get("extensions", [])}
    return [{"id": s["id"], "name": s["name"], "is_default": s["is_default"], "unavailable": s["unavailable"],
             "extensions": len(s["extensions"]),
             "free_extensions": sum(1 for e in s["extensions"] if not e["unavailable"]),
             "extension_list": [{"id": e["id"], "label": e["label"], "target": targets.get(e["id"], ""),
                                 "unavailable": e["unavailable"]} for e in s["extensions"]]}
            for s in status()]


def transfer_plan(request: dict, call_agent: Optional[dict]) -> tuple:
    """(agent, prefer) for a Transfer request from the dashboard:
    {"ext_id": ...} one of any agent's extensions (that agent's others are
    tried next if it is busy); {"target": "205"} any extension or number,
    that one only; {} the next free extension of the call's own agent."""
    if request.get("target"):
        e = _clean_extension({"target": request["target"], "label": f"Extension {request['target']}",
                              "daily_limit": 0, "hours_start": "00:00", "hours_end": "23:59",
                              "days": list(range(7))})
        return {"id": "manual", "name": (call_agent or {}).get("name", "agent"), "extensions": [e]}, e["id"]
    ext_id = request.get("ext_id") or ""
    if ext_id:
        for a in get()["agents"]:
            if any(e["id"] == ext_id for e in a.get("extensions", [])):
                return a, ext_id
        raise ValueError("That extension no longer exists. Reload the page.")
    if call_agent and call_agent.get("extensions"):
        return find_agent(call_agent["id"]) or call_agent, ""
    raise ValueError("Choose an extension or type a number to transfer to.")


# ---- office hours (when the live agents take calls) ----

_DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def office_hours(agent: Optional[dict] = None) -> dict:
    """When a colleague can call back: the days and hours of the agent's
    live-agent extensions that are on (no agent given: all agents'), from
    the earliest start to the latest finish. None set up: the company
    calling hours (Settings > Calling)."""
    def on(agents: list) -> list:
        return [e for a in agents for e in (a or {}).get("extensions", []) if e.get("enabled", True) and e.get("days")]
    exts = (on([agent]) if agent else []) or on(get()["agents"])
    if not exts:
        w = _company_window()
        return {"days": sorted(set(w["days"])) or [0, 1, 2, 3, 4], "start": w["hours_start"], "end": w["hours_end"]}
    return {"days": sorted({d for e in exts for d in e["days"]}),
            "start": min(e["hours_start"] for e in exts), "end": max(e["hours_end"] for e in exts)}


def _say_clock(hm: str) -> str:
    """"09:00" -> "9 am", "17:30" -> "5:30 pm", "12:00" -> "12 noon"."""
    h, m = (int(x) for x in hm.split(":"))
    if (h, m) == (12, 0):
        return "12 noon"
    if (h, m) in ((0, 0), (23, 59)):
        return "midnight"
    ampm = "am" if h < 12 else "pm"
    h = h % 12 or 12
    return f"{h} {ampm}" if m == 0 else f"{h}:{m:02d} {ampm}"


def _say_days(days: list) -> str:
    days = sorted(set(days))
    if days == list(range(7)):
        return "every day"
    if len(days) > 2 and days == list(range(days[0], days[-1] + 1)):
        return f"{_DAY_NAMES[days[0]]} to {_DAY_NAMES[days[-1]]}"
    names = [_DAY_NAMES[d] for d in days]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def office_hours_text(agent: Optional[dict] = None) -> str:
    """The office hours as the agent says them: "Monday to Friday, 9 am to 5:30 pm"."""
    h = office_hours(agent)
    if h["start"] == "00:00" and h["end"] >= "23:59":
        return _say_days(h["days"]) + ", at any time"
    return f"{_say_days(h['days'])}, {_say_clock(h['start'])} to {_say_clock(h['end'])}"


def in_office_hours(at: datetime, agent: Optional[dict] = None) -> bool:
    h = office_hours(agent)
    local = at.astimezone(_tz())
    return local.weekday() in h["days"] and h["start"] <= local.strftime("%H:%M") < h["end"]


def next_office_time(agent: Optional[dict] = None, after: Optional[datetime] = None) -> datetime:
    """The first moment at or after `after` (default: now) inside office
    hours, in UTC."""
    h = office_hours(agent)
    tz = _tz()
    t = (after or datetime.now(timezone.utc)).astimezone(tz)
    sh, sm = (int(x) for x in h["start"].split(":"))
    for i in range(8):
        day = t + timedelta(days=i)
        if day.weekday() not in h["days"]:
            continue
        opens = day.replace(hour=sh, minute=sm, second=0, microsecond=0)
        if i == 0 and in_office_hours(t, agent):
            return t.astimezone(timezone.utc)
        if opens >= t:
            return opens.astimezone(timezone.utc)
    return t.astimezone(timezone.utc)


def callback_time(when: str = "", agent: Optional[dict] = None) -> tuple:
    """(due, moved): when to call back for what they said (`when`; nothing
    or "office hours": as soon as a colleague may be free), kept inside
    office hours. `moved`: the time they asked for was outside them."""
    from app.services import call_rules
    w = (when or "").strip().lower()
    if not w or w in ("office hours", "any time", "anytime", "asap", "as soon as possible"):
        soon = datetime.now(timezone.utc) + timedelta(minutes=30)
        soon = soon.replace(second=0, microsecond=0) + timedelta(minutes=-soon.minute % 15)   # a round time
        return next_office_time(agent, soon), False
    at = call_rules.callback_at(when)
    if in_office_hours(at, agent):
        return at, False
    return next_office_time(agent, at), True


def say_when(at: datetime) -> str:
    """A time as the agent says it: "today at 3 pm", "tomorrow at 9:30 am",
    "Monday the 14th at 10 am"."""
    local = at.astimezone(_tz())
    today = _now_local().date()
    clock = _say_clock(local.strftime("%H:%M"))
    if local.date() == today:
        return f"today at {clock}"
    if local.date() == today + timedelta(days=1):
        return f"tomorrow at {clock}"
    n = local.day
    suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{_DAY_NAMES[local.weekday()]} the {n}{suffix} at {clock}"


# ---- the callback offer (all live agents busy) ----

CALLBACK_OFFER = ("I'm sorry, none of my colleagues can take your call right now. Would you like one of them to "
                  "call you back, and if so, when would suit you? Or you can leave a message for them.")


def callback_offer(agent: Optional[dict] = None) -> str:
    """CALLBACK_OFFER with the office hours: what the agent says when nobody
    can take the call."""
    return ("I'm sorry, none of my colleagues is free to take your call right now. Our office hours are "
            f"{office_hours_text(agent)}. Would you like one of them to call you back during those hours? "
            "Or you can leave a message for them.")

_YES = re.compile(r"\b(yes|yeah|yep|yup|sure|ok(ay)?|please|go on|that'?d be (great|good|fine)|sounds good|"
                  r"call me|ring me|fine|of course|definitely)\b")
_NO = re.compile(r"\b(no|nope|nah|not really|don'?t (bother|worry)|no need|i'?ll call|i will call|"
                 r"no thanks?)\b")


_MESSAGE = re.compile(r"\b((leave|take|pass on|give (them|him|her)) (a |my |the )?(message|voicemail|note)|"
                      r"message|voicemail)\b")


def callback_reply(text: str) -> tuple:
    """The applicant's answer to CALLBACK_OFFER: ("yes", when) / ("no", "")
    / ("message", "") / ("unclear", "")."""
    from app.services import call_intents
    low = call_intents.normalize(text or "")
    if _MESSAGE.search(low) and not re.search(r"\b(no|don'?t|not)\b[^.]{0,15}\bmessage", low):
        return "message", ""
    when = call_intents.callback_when(text or "")
    if when:
        return "yes", when
    if _NO.search(low) and not _YES.search(low):
        return "no", ""
    if _YES.search(low):
        return "yes", ""
    return "unclear", ""


def callback_confirm(when: str, agent: Optional[dict] = None) -> str:
    """The confirmation, with the time it is booked for (kept inside office hours)."""
    try:
        due, moved = callback_time(when, agent)
    except Exception:
        return (f"Lovely. I've booked a call back for {when}, and one of my colleagues will ring you then." if when
                else "Lovely. One of my colleagues will call you back as soon as one is free, during office hours.")
    first = (f"That time is outside our office hours, which are {office_hours_text(agent)}, so " if moved else
             "Lovely. ")
    return first + f"I've booked a call back for {say_when(due)}, and one of my colleagues will ring you then."


MESSAGE_PROMPT = "Of course. Please go ahead with your message, and I'll pass it on to the team."
MESSAGE_THANKS = "Thank you. I've passed your message on, and a colleague will get back to you. Goodbye."


# ---- asking for a person ----

_PERSON = re.compile(
    r"\b(transfer (me|my call|the call|this call|it|us)|put me (through|on to|onto)|connect me (to|with)|"
    r"(speak|talk|chat) (to|with) (a |an |the |your |some )?(real |live |actual |proper )?"
    r"(human|person|agent|operator|manager|supervisor|someone|somebody|anyone|colleague|recruiter|consultant|"
    r"representative|advisor|adviser|member of (staff|the team|your team)|team member)|"
    r"(live|real|human) (agent|person|operator|being)|(a|an) (human|real person)|"
    r"(is there|can i get|get me) (someone|somebody|anyone|a person|a human)|"
    r"not (a|an|the) (robot|bot|machine|ai))\b", re.I)
_NOT_PERSON = re.compile(r"\b(don'?t|do not|no need to|not)\b[^.?!]{0,12}\b(transfer|speak|talk|connect|need)\b"
                         r"|\bcancel\b", re.I)


def asks_for_person(text: str) -> bool:
    """"Can I speak to a real person?", "transfer my call to a live agent",
    "put me through to the manager" (and not "I don't need to speak to anyone")."""
    t = text or ""
    return bool(_PERSON.search(t)) and not _NOT_PERSON.search(t)


# ---- voicemail (answering machines) ----

def voicemail_message(name: str = "", agent: str = "", company: str = "", job: str = "") -> str:
    """What to leave on an answering machine; "" when that is switched off."""
    vm = get()["voicemail"]
    if not vm.get("enabled", True):
        return ""
    first = ((name or "").split() or [""])[0]
    text = (str(vm.get("message") or "").strip() or DEFAULT_VOICEMAIL_MESSAGE)
    text = (text.replace("{name}", first).replace("{agent}", agent or "the team")
                .replace("{company}", company or "our company").replace("{job}", job or "a job"))
    return re.sub(r"\s+([,.!?])", r"\1", re.sub(r"\s{2,}", " ", text)).strip()


# ---- referrals ----

def referral_offer() -> Optional[dict]:
    r = get()["referral"]
    return r if r.get("enabled") and r.get("amount") else None


def referral_message(offer: dict, company: str) -> str:
    """The saved referral offer wording with {company} and {amount} filled in."""
    text = str(offer.get("message") or "").strip() or DEFAULT_REFERRAL_MESSAGE
    return (text.replace("{company}", company or "our company")
                .replace("{amount}", amount_words(offer.get("amount") or 0)))


def amount_words(amount: float) -> str:
    """The amount as the agent says it: 50 -> "£50", 25.5 -> "£25.50"."""
    return f"£{int(amount)}" if float(amount).is_integer() else f"£{amount:.2f}"


def referrals() -> list:
    return store.load_list(_REFERRALS)


def add_referral(call: dict, name: str, phone: str, said: str = "") -> dict:
    a = call.get("applicant") or {}
    item = {"id": uuid.uuid4().hex[:12], "created_at": datetime.now(timezone.utc).isoformat(),
            "name": (name or "").strip()[:120], "phone": (phone or "").strip()[:40],
            "referred_by": " ".join(x for x in (a.get("first_name"), a.get("last_name")) if x),
            "referred_by_phone": a.get("phone", ""), "call_id": call.get("id", ""),
            "job": (call.get("job") or {}).get("job_title", ""), "agent": call.get("agent_name", ""),
            "amount": get()["referral"]["amount"], "said": (said or "")[:400],
            "queued_call_id": "", "status": "new", "note": ""}
    store.put_item(_REFERRALS, item)
    logger.info(f"Referral from {item['referred_by'] or item['referred_by_phone']}: {item['name']} {item['phone']}")
    return item


def update_referral(item_id: str, **changes) -> Optional[dict]:
    item = store.get_item(_REFERRALS, item_id)
    if not item:
        return None
    item.update({k: v for k, v in changes.items() if k in ("status", "note", "queued_call_id")})
    store.put_item(_REFERRALS, item)
    return item


def delete_referral(item_id: str) -> bool:
    return store.delete_items(_REFERRALS, [item_id]) > 0
