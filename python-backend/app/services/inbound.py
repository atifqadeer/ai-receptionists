"""
Inbound calls: the agent answers an extension on your PBX automatically.

The backend registers the inbound extension (e.g. 428) on the PBX like a
desk phone. Every call to that extension is answered at once: the agent
greets the caller with the greeting from Agent Setup, then listens and
answers from the knowledge base (the same AI agent as the chat and the
call simulators) until the caller says goodbye or hangs up.

- registration and audio: sip_dialer.SipPhone (pyVoIP), on its own local
  SIP port, so it runs alongside the outbound SIP account. When the inbound
  extension IS the outbound SIP account (same server and username), that
  one registration places and answers calls.
- speaking and listening: sip_dialer.SipCallSession (barge-in, Whisper)
- the replies: AIAgent.process_message, run on the main event loop
- a log of each call (caller, transcript): MySQL (calls "inbound_calls"), and a
  recording + event log in data/call_audit/

A watchdog thread keeps the extension registered: it retries every 30
seconds when the PBX is unreachable and re-applies saved settings.
"""

import asyncio
import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from loguru import logger

from app.core import store
from app.services import call_rules
from app.services import telephony
from app.services import call_intents, deepgram_agent, dnc, follow_ups
from app.services.sip_dialer import (AUDIT_DIR, RING_TIMEOUT, SipCallSession, SipError, SipPhone, _account,
                                      cancel_invite, dial_target, sip_phone, whisper_model)

KEEP_CALLS = 1000           # newest inbound calls kept in the log (recordings: sip_dialer.AUDIT_KEEP)
WATCHDOG_SECONDS = 30       # how often the registration is checked
SILENT_TURNS = 3            # caller silent this many times in a row: goodbye

_GOODBYE = re.compile(r"\b(bye|goodbye|good bye|that'?s all|that is all|nothing else|hang up)\b", re.I)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---- call log ----

_store_lock = threading.Lock()


def _load() -> list:
    try:
        return store.load_list("inbound_calls")
    except Exception as e:
        logger.warning(f"Could not read inbound calls: {e}")
    return []


def _load_for_write() -> list:
    """The log, for a change that is saved back. A failed read raises instead
    of giving [], which the save would take as "every call was deleted"."""
    return store.load_list("inbound_calls")


def _save(calls: list) -> None:
    store.save_list("inbound_calls", calls[-KEEP_CALLS:])


def list_calls(direction: str = "inbound") -> list:
    """Newest first. direction: "inbound" (answered on the extension) or
    "outbound" (dialled from the Make Outbound Call dial pad)."""
    with _store_lock:
        return [c for c in reversed(_load()) if c.get("direction", "inbound") == direction]


def clear_calls(direction: str = "inbound") -> None:
    with _store_lock:
        _save([c for c in _load_for_write() if c.get("direction", "inbound") != direction])


def get_call(call_id: str) -> Optional[dict]:
    with _store_lock:
        return next((c for c in _load() if c["id"] == call_id), None)


def delete_call(call_id: str) -> bool:
    with _store_lock:
        calls = _load_for_write()
        kept = [c for c in calls if c["id"] != call_id]
        _save(kept)
        return len(kept) != len(calls)


def audit_path(call: dict) -> Optional[Path]:
    """The call's folder in data/call_audit (recording + event log), while it is kept."""
    name = call.get("audit_dir") or ""
    if name and not ("/" in name or "\\" in name or ".." in name) and (AUDIT_DIR / name).is_dir():
        return AUDIT_DIR / name
    # Calls logged before audit_dir was saved: the folder ends with the call id.
    short = re.sub(r"[^0-9a-f]", "", str(call.get("id") or ""))[:8]
    if len(short) == 8 and AUDIT_DIR.is_dir():
        found = sorted(AUDIT_DIR.glob(f"*_{short}"))
        if found:
            return found[-1]
    return None


def call_events(call: dict) -> list:
    path = audit_path(call)
    events = []
    if path and (path / "events.jsonl").exists():
        for line in (path / "events.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
    return events


def recording_file(call: dict) -> Optional[Path]:
    path = audit_path(call)
    return path / "call.wav" if path and (path / "call.wav").exists() else None


def stats(calls: list) -> dict:
    """Totals for the Inbound Calls page."""
    tz = telephony.app_timezone()
    today = datetime.now(tz).date()

    def is_today(iso: str) -> bool:
        try:
            d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            return False
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(tz).date() == today

    durations = []
    for c in calls:
        if c.get("answered_at") and c.get("ended_at"):
            try:
                durations.append((datetime.fromisoformat(c["ended_at"]) -
                                  datetime.fromisoformat(c["answered_at"])).total_seconds())
            except ValueError:
                pass
    return {
        "total": len(calls),
        "today": sum(1 for c in calls if is_today(c.get("started_at") or "")),
        # A call that ended with a decision (DNC, not interested, ...) was still answered and completed.
        "completed": sum(1 for c in calls if c.get("status") in ("completed", "dnc", "not_interested", "wrong_number",
                                                                  "callback", "voicemail", "hung_up", "dropped")),
        "hung_up": sum(1 for c in calls if c.get("status") == "hung_up"),
        "dnc": sum(1 for c in calls if c.get("status") == "dnc"),
        "not_interested": sum(1 for c in calls if c.get("status") == "not_interested"),
        "failed": sum(1 for c in calls if c.get("status") == "failed"),
        "live": sum(1 for c in calls if c.get("status") in ("ringing", "in_progress")),
        "avg_seconds": round(sum(durations) / len(durations)) if durations else 0,
        "unique_callers": len({c.get("caller_number") for c in calls}),
    }


def _add_call(record: dict) -> None:
    with _store_lock:
        calls = _load_for_write()
        calls.append(record)
        _save(calls)


def _update_call(call_id: str, **changes) -> None:
    if "transcript" in changes:          # Call Rules: card / ID numbers are not kept
        changes["transcript"] = call_rules.redact_transcript(changes["transcript"])
    if changes.get("outcome_said"):
        changes["outcome_said"] = call_rules.redact(changes["outcome_said"])
    with _store_lock:
        calls = _load_for_write()
        for c in calls:
            if c["id"] == call_id:
                c.update(changes)
                break
        _save(calls)


def _iso(value, fallback: str) -> str:
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return fallback
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")


def log_browser_call(data: dict) -> str:
    """Make Outbound Call > "Test in browser": the page sends the finished
    call (its number, name, times and transcript) and it is logged with the
    dial-pad calls, so it shows in Recent calls and Analytics. Saved once,
    at the end, so an abandoned browser call never sits "in progress"."""
    now = _now()
    started = _iso(data.get("started_at"), now)
    ended = _iso(data.get("ended_at"), now)
    if ended < started:
        ended = started
    transcript = []
    for m in (data.get("transcript") or [])[:500]:
        if not isinstance(m, dict):
            continue
        text_ = str(m.get("text") or "").strip()[:4000]
        if text_ and m.get("role") in ("agent", "caller"):
            transcript.append({"role": m["role"], "text": text_})
    record = {
        "id": uuid.uuid4().hex, "direction": "outbound", "channel": "browser",
        "caller_number": re.sub(r"[^\d+*#]", "", str(data.get("number") or ""))[:20],
        "caller_name": str(data.get("name") or "").strip()[:80], "extension": None,
        "status": "completed", "started_at": started, "answered_at": started, "ended_at": ended,
        "ended_by": "caller", "transcript": call_rules.redact_transcript(transcript), "error": None,
        "agent_id": None, "agent_name": str(data.get("agent_name") or "").strip()[:80] or None,
    }
    _add_call(record)
    logger.info(f"Browser test call logged ({len(transcript)} turns)")
    return record["id"]


def close_interrupted_calls() -> None:
    """At startup: calls still marked live were cut off when the backend
    stopped (restart, reload, crash). Mark them failed instead of leaving
    them "dialing" or "in progress" for ever."""
    with _store_lock:
        calls = _load_for_write()
        changed = 0
        for c in calls:
            if c.get("status") in ("dialing", "ringing", "in_progress"):
                c.update(status="failed", ended_at=c.get("ended_at") or _now(),
                         error="The backend stopped or restarted during this call.")
                changed += 1
        if changed:
            _save(calls)
            logger.info(f"Calls: marked {changed} call(s) interrupted by a backend restart as failed")


# ---- the inbound line ----

def line_credentials(settings: dict) -> dict:
    """SIP account for the inbound extension. Server and port default to
    the outbound SIP Account's."""
    inbound = telephony.inbound_settings(settings)
    sip = settings.get("credentials", {}).get("sip", {})
    return {
        "server": inbound.get("server") or sip.get("server") or "",
        "port": inbound.get("port") or (sip.get("port") if not inbound.get("server") else "") or "5060",
        "username": str(inbound.get("extension") or ""),
        "password": inbound.get("password") or "",
        "local_port": inbound.get("local_port") or "5064",
    }


class InboundLine:
    def __init__(self):
        # Its own RTP ports, so inbound and outbound calls never collide.
        self.phone = SipPhone(rtp_low=20202, rtp_high=20400, on_call=self._on_call, label="Inbound")
        self.agent = None
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.active: set = set()
        self.active_lock = threading.Lock()
        self.state = {"state": "disabled", "message": "Inbound calls are turned off."}
        self._poke = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self, agent, loop: asyncio.AbstractEventLoop) -> None:
        self.agent, self.loop = agent, loop
        try:
            close_interrupted_calls()
        except Exception as e:
            logger.warning(f"Could not tidy up interrupted calls: {e}")
        if self._thread is None:
            self._thread = threading.Thread(target=self._watchdog, daemon=True, name="inbound-line")
            self._thread.start()

    def apply(self) -> None:
        """Re-read the settings now (after they are saved)."""
        self._poke.set()

    def stop(self) -> None:
        self._stop.set()
        self._poke.set()
        self._share_outbound(False)
        self.phone.stop()

    def status(self) -> dict:
        inbound = telephony.inbound_settings(telephony.load_settings())
        with self.active_lock:
            active = len(self.active)
        return {**self.state, "enabled": bool(inbound.get("enabled")),
                "extension": inbound.get("extension") or "", "active_calls": active}

    def _share_outbound(self, on: bool) -> None:
        """Answer (or stop answering) calls on the outbound SIP Account's
        own registration."""
        sip_phone.on_call = self._on_call if on else None
        if sip_phone.phone is not None:
            sip_phone.phone.callCallback = sip_phone.on_call

    @staticmethod
    def _same_as_outbound(settings: dict, creds: dict) -> bool:
        """The inbound extension is the outbound SIP Account itself (e.g.
        both 428): registering it twice would make the two fight, so the
        one registration places and answers calls."""
        sip = settings.get("credentials", {}).get("sip", {})
        if settings.get("provider") != "sip" or not sip.get("server") or not creds["server"]:
            return False
        a, b = _account(sip), _account(creds)
        return a[:3] == b[:3]   # server, port, username

    def _watchdog(self) -> None:
        last_key = None
        fails = 0   # registrations refused in a row: retry less often each time
        while not self._stop.is_set():
            poked = self._poke.is_set()
            self._poke.clear()
            if poked:
                fails = 0
            try:
                settings = telephony.load_settings()
                inbound = telephony.inbound_settings(settings)
                creds = line_credentials(settings)
                key = _account(creds) if creds["server"] else None
                shared = bool(inbound.get("enabled")) and bool(creds["username"]) and self._same_as_outbound(settings, creds)
                self._share_outbound(shared)
                if shared:
                    if self.phone.phone is not None:
                        self.phone.stop()
                    sip = settings["credentials"]["sip"]
                    try:
                        sip_phone.ensure(sip)
                        self._share_outbound(True)
                        server, port = _account(sip)[:2]
                        self.state = {"state": "registered",
                                      "message": f"Extension {creds['username']} (the SIP Account above) is registered on "
                                                 f"{server}:{port}. Calls to it are answered by the agent; "
                                                 "it also places the outbound job calls."}
                    except SipError as e:
                        self.state = {"state": "error", "message": f"{e} Retrying in {self._retry_wait(fails + 1)} seconds."}
                        fails += 1
                        logger.warning(f"Inbound: {e}")
                elif not inbound.get("enabled"):
                    if self.phone.phone is not None:
                        self.phone.stop()
                        logger.info("Inbound: extension unregistered (turned off)")
                    self.state = {"state": "disabled", "message": "Inbound calls are turned off."}
                elif not (creds["server"] and creds["username"] and creds["password"]):
                    self.phone.stop()
                    self.state = {"state": "error", "message": "Enter the extension, its password and the SIP server "
                                                               "(or set the server on the SIP Account above)."}
                elif self._clashes_with_outbound(settings, creds):
                    self.phone.stop()
                    self.state = {"state": "error", "message": "The inbound line needs a different 'Local SIP port' "
                                                               "from the outbound SIP Account (e.g. 5064)."}
                elif poked or key != last_key or not self.phone.registered():
                    try:
                        self.phone.ensure(creds)
                        self.state = {"state": "registered",
                                      "message": f"Extension {creds['username']} is registered on "
                                                 f"{key[0]}:{key[1]}. Calls to it are answered by the agent."}
                    except SipError as e:
                        self.state = {"state": "error", "message": f"{e} Retrying in {self._retry_wait(fails + 1)} seconds."}
                        fails += 1
                        logger.warning(f"Inbound: {e}")
                last_key = key
            except Exception as e:
                self.state = {"state": "error", "message": f"Inbound line error: {e}"}
                logger.warning(f"Inbound line error: {e}")
            if self.state.get("state") != "error":
                fails = 0
            self._poke.wait(self._retry_wait(fails))

    @staticmethod
    def _retry_wait(fails: int) -> int:
        """Seconds until the next check. A PBX that refuses registrations is
        often rate-limiting us (FreePBX Responsive Firewall, fail2ban):
        retrying every 30 s keeps the block alive, so back off to 5 min."""
        return WATCHDOG_SECONDS if fails <= 1 else min(300, WATCHDOG_SECONDS * 2 ** (fails - 1))

    @staticmethod
    def _clashes_with_outbound(settings: dict, creds: dict) -> bool:
        sip = settings.get("credentials", {}).get("sip", {})
        if settings.get("provider") != "sip" or not sip.get("server"):
            return False
        return str(sip.get("local_port") or 5062) == str(creds["local_port"] or 5064)

    def _on_call(self, call) -> None:
        """pyVoIP runs this in its own thread for each incoming call."""
        settings = telephony.load_settings()
        inbound = telephony.inbound_settings(settings)
        caller = call.request.headers.get("From") or {}
        number = caller.get("number") or caller.get("address") or "unknown"
        with self.active_lock:
            busy = len(self.active) >= max(1, int(inbound.get("max_concurrent") or 2))
            if not busy:
                self.active.add(call.call_id)
        if busy or self.agent is None or self.loop is None:
            logger.info(f"Inbound: call from {number} refused (line busy)")
            try:
                call.deny()
            except Exception:
                pass
            return
        try:
            InboundCallSession(settings, call, self.loop, self.agent).run()
        finally:
            with self.active_lock:
                self.active.discard(call.call_id)


class InboundCallSession(SipCallSession):
    """Answer, greet, then listen and reply until the call ends."""

    AUDIT_FIRST_EVENT = "incoming"

    DIRECTION = "inbound"
    hangup_requested = False
    meeting_state: dict = None      # set per call in __init__

    def __init__(self, settings: dict, call, loop: asyncio.AbstractEventLoop, agent,
                 number: str = "", name: str = ""):
        if call is not None:
            caller = call.request.headers.get("From") or {}
            number = caller.get("number") or caller.get("address") or "unknown"
            # pyVoIP leaves a quote on display names: '"Atif Developer" <sip:..>' -> 'Atif Developer"'
            name = caller.get("caller") or ""
        self.caller_number = number
        self.caller_name = (name or "").strip().strip("\"'").strip()
        super().__init__(settings, self.caller_number, uuid.uuid4().hex, loop, make_conversation=None)
        self.call = call
        self.agent = agent
        self.inbound = telephony.inbound_settings(settings)
        self.conv_id = f"{'dialed' if self.DIRECTION == 'outbound' else 'inbound'}-{self.call_id[:12]}"
        self.meeting_state = {}       # a meeting request waiting for its day and time
        if call is not None:
            # Inbound: the default agent (Settings > Agent > Agents Setup) answers,
            # and its live-agent extensions take transfers.
            try:
                from app.services import outbound_agents
                self.out_agent = outbound_agents.default_agent()
            except Exception as e:
                logger.warning(f"Inbound call: default agent not loaded ({e}); no live-agent transfer")

    def _greeting(self, cfg) -> str:
        return (self.inbound.get("greeting") or cfg.greeting or "Hello, how can I help you?").strip()

    out_agent: dict = None          # the dial pad's chosen Outbound Agent (name, live-agent extensions)

    def _system_prompt(self, situation: str = "", max_len: Optional[int] = None) -> str:
        """The AI model's instructions for this call: the agent's rules, this
        call's details, then the knowledge (shortened to fit max_len)."""
        prompt = ""
        if self.out_agent:
            prompt += (f"\n\nON THIS CALL your name is {self.out_agent['name']}: introduce yourself and answer "
                       f"as {self.out_agent['name']}.")
            if self.out_agent.get("extensions"):
                prompt += (" If they ask to speak to a person, a live agent or to be transferred, call transfer_call "
                           "(or, without it, say you will put them through to a colleague): the call is then "
                           "transferred for you. Never say you can't transfer them.")
            else:
                prompt += (" Nobody is set up to take transfers: if they ask for a person, apologise and offer a "
                           "call back at a time that suits them, or to take a message for the team.")
            if self._transfer_on_interest():
                prompt += (" If they say they are interested or looking for work, say you will put them through to "
                           "a colleague for the next steps and ask them to hold the line, then call end_call with "
                           "outcome interested (the call is transferred for you: don't say goodbye).")
        if situation:
            prompt += "\n\nTHIS CALL:\n" + situation
        history = self._history_context()
        if history:
            prompt += "\n\n" + history
        return self.agent._build_system_prompt(call_info=prompt.strip(), max_len=max_len)

    _history: Optional[str] = None

    def _history_context(self) -> str:
        """Earlier conversations with this number (call_history), looked up once per call."""
        if self._history is None:
            from app.services import call_history
            self._history = call_history.prompt_context(self.caller_number, self.call_id)
            if self._history:
                self.audit.event("previous_conversations", found=self._history.count("\n- ") + 1)
        return self._history

    def _transfer_on_interest(self) -> bool:
        """Make Outbound Call: put interested people through to the agent's live agents."""
        a = self.out_agent or {}
        return self.DIRECTION == "outbound" and bool(a.get("extensions")) and a.get("transfer_on_interest", True)

    _INTERESTED = re.compile(
        r"\b((i'?m|i am|we'?re|we are) (very |really |definitely |actually |still )?(interested|looking)|"
        r"sounds (good|great|interesting)|i'?d (like|love) (to|that)|go ahead|sign me up|tell me more|"
        r"yes,? (please|i am|i'm|definitely)|i want (to apply|the job|it))\b", re.I)
    _YES = re.compile(r"^\W*(yes|yeah|yep|yup|sure|definitely|absolutely|of course|i am|i do|certainly)\b", re.I)

    def _is_interested(self, heard: str, turn_no: int, greeting: str) -> bool:
        """They said they're interested: plainly at any point, or a plain
        yes to an opening that asked whether they're looking / interested."""
        t = heard.strip()
        if re.search(r"\bnot (really |at all |even )?(interested|looking)\b", t, re.I) or "?" in t:
            return False
        if self._INTERESTED.search(t):
            return True
        return turn_no == 1 and bool(self._YES.search(t)) and bool(re.search(r"\b(interested|looking)\b", greeting, re.I))

    def _wants_person(self, heard: str) -> bool:
        """They asked for a person ("transfer me to a live agent", "can I
        speak to someone?")."""
        from app.services import outbound_agents
        return outbound_agents.asks_for_person(heard)

    def _transfer_check(self, reason: str) -> str:
        """The Voice Agent's transfer_call: "" when an extension may take
        the call now (the call loop then puts them through), else why not."""
        from app.services import outbound_agents
        hours = f"; office hours: {outbound_agents.office_hours_text(self.out_agent)}"
        if not (self.out_agent and self.out_agent.get("extensions")):
            return "no live agents are set up" + hours
        if not outbound_agents.available_extensions(outbound_agents.find_agent(self.out_agent["id"]) or self.out_agent):
            return "no live agent is free (busy, at their limit or outside office hours)" + hours
        self.audit.event("transfer_requested", by="caller", reason=reason)
        return ""

    def _take_message(self, message: str, number: str = "", why: str = "") -> None:
        """A message for the team: on the Follow-ups page, to call them back."""
        source = "dial pad" if self.DIRECTION == "outbound" else "inbound call"
        phone = (number or "").strip() or (self.caller_number if self.caller_number != "unknown" else "")
        follow_ups.add("callback", source, phone=phone, name=self.caller_name, when="office hours",
                       said=message, ref=self.call_id,
                       note=f"Message for the team: {message}" + (f" ({why})" if why else "") +
                            f". Agent: {(self.out_agent or {}).get('name', '')}.")
        self.audit.event("message_taken", message=message, number=number)
        _update_call(self.call_id, message=message)

    def _voicemail_line(self) -> str:
        from app.services import outbound_agents
        cfg = self.agent.get_config()
        return outbound_agents.voicemail_message(self.caller_name, (self.out_agent or {}).get("name") or cfg.agent_name,
                                                 cfg.company_name)

    def request_transfer(self, request: dict) -> str:
        """The dashboard's Transfer button: check the choice now (so a wrong
        one is reported at once), then the call loop puts them through.
        Returns where the call is going, for the dashboard."""
        from app.services import outbound_agents
        if not self._answered():
            raise ValueError("The call isn't connected yet: transfer once they answer.")
        if self.transfer_request or self.ending:
            raise ValueError("The call is already being transferred or ended.")
        agent, prefer = outbound_agents.transfer_plan(request, self.out_agent)
        ext = next((e for e in agent["extensions"] if e["id"] == prefer), None)
        self.transfer_request = dict(request)
        return ext["label"] if ext else f"the next free extension of {agent['name']}"

    def _put_through(self, turn, request: Optional[dict] = None, line: Optional[str] = "") -> None:
        """Transfer to a live-agent extension; all busy: offer a callback
        (Follow-ups page). `request`: from the Transfer button (which
        extension or number); None: the person asked for someone, so the
        next free extension of the call's Outbound Agent."""
        from app.services import outbound_agents
        if request is None and not (self.out_agent and self.out_agent.get("extensions")):
            # They asked for a person, but nobody takes transfers: callback or message.
            why = "no live agents are set up"
            self.audit.event("transfer_requested", by="caller", agent="", prefer="", result=why)
            self._after_offer(self.offer_callback(why, self.out_agent), {"name": (self.out_agent or {}).get("name", "")})
            return
        agent, prefer = outbound_agents.transfer_plan(request or {}, self.out_agent)
        if line is None:
            self.ending = True             # already said (the Voice Agent)
        else:
            turn(line or ("Of course. Let me put you through to one of my colleagues now. Please hold the line."
                          if request is None else
                          "I'm going to put you through to one of my colleagues now. Please hold the line."), end=True)
        source = "dial pad" if self.DIRECTION == "outbound" else "inbound call"
        self.audit.event("transfer_requested", by="dashboard" if request is not None else "caller",
                         agent=agent.get("name", ""), prefer=prefer)

        def done(result: dict) -> None:
            self._after_offer(result, agent)

        self.transfer_to_live_agent(agent, done, prefer=prefer)

    def _after_offer(self, result: dict, agent: dict) -> None:
        """A transfer's result: keep it on the call; a callback or a message
        goes on the Follow-ups page."""
        source = "dial pad" if self.DIRECTION == "outbound" else "inbound call"
        _update_call(self.call_id, transfer=result)
        if result["status"] == "message":
            try:
                self._take_message(result.get("message") or "", why=result.get("reason", ""))
            except Exception as e:
                logger.warning(f"Call {self.call_id[:8]}: message not recorded: {e}")
            return
        if result["status"] == "callback":
            try:
                from app.services import outbound_agents
                due = (datetime.fromisoformat(result["due_at"]) if result.get("due_at") else
                       outbound_agents.callback_time(result.get("when") or "", agent if agent.get("extensions") else None)[0])
                follow_ups.add("callback", source,
                               phone=self.caller_number if self.caller_number != "unknown" else "",
                               name=self.caller_name, when=result.get("when") or "office hours", due_at=due,
                               said=result.get("said", ""), ref=self.call_id,
                               note=f"Live-agent transfer - call back: {result.get('reason', '')}. "
                                    f"Agent: {agent.get('name', '')}.")
            except Exception as e:
                logger.warning(f"Call {self.call_id[:8]}: callback not recorded: {e}")

    # What the agent says when the caller decides (see call_intents).
    DECISION_LINES = {
        "do_not_call": ("I completely understand, and I'm sorry for disturbing you. I've added your number to our "
                        "do-not-call list, so you won't be called again. Goodbye."),
        "not_interested": "No problem at all, thank you for letting me know. Have a great day. Goodbye.",
        "end_call": "Of course. Thank you for your time. Goodbye.",
        "wrong_number": "I'm so sorry about that, I must have the wrong number. Have a good day. Goodbye.",
        "abusive": "I'm sorry you feel that way. I'll end the call here. Goodbye.",
        "voicemail": "",
        "unreachable": "",
        "callback": "",
    }
    # Inbound: the caller rang us, so only these end the call (and "not
    # interested" only on its own: "I'm not interested in X, I want Y" is a request).
    DECISIONS = ("do_not_call", "abusive", "wrong_number", "not_interested", "end_call", "callback")
    STANDALONE_WORDS = 8

    def _decision(self, heard: str, turn_no: int, greeting: str) -> "tuple | None":
        """(outcome, what to say) when the caller has decided, else None."""
        decision = call_intents.detect(heard, allow_voicemail=self.DIRECTION == "outbound" and self.in_machine_window(turn_no))
        if decision is None and turn_no == 1 and self.DIRECTION == "outbound" and call_intents.is_bare_no(heard) \
                and re.search(r"\b(interested|looking)\b", greeting.lower()):
            decision = "not_interested"      # "no" to "are you looking for a new role?"
        rebuttal = self._rebuttal()
        if rebuttal is not None and decision in (None, "not_interested"):
            # Lead Generation step 2: the first no gets "Ask once more" and
            # the call goes on; a no to that gets "If they still say no".
            hit = rebuttal.hear(heard, said_no=decision == "not_interested")
            if hit:
                self.audit.event("not_interested_rebuttal", step=hit[0], heard=heard)
                if hit[0] == "retry":
                    self.retry_line = hit[1]
                    return None
                return rebuttal.outcome, hit[1]
        if decision not in self.DECISIONS:
            return None
        if decision in ("not_interested", "wrong_number", "callback") and self.DIRECTION == "inbound" \
                and len(heard.split()) > self.STANDALONE_WORDS:
            return None
        said = self.DECISION_LINES.get(decision, "")
        if decision == "not_interested":
            # Settings > Agent > Scripts > Response scripts.
            from app.services import call_scripts
            said = call_scripts.get()["not_interested"] + " Have a great day. Goodbye."
        if decision == "voicemail":
            said = self._voicemail_line()
        if decision == "callback":
            when = call_intents.callback_when(heard)
            said = (f"No problem at all. We'll call you back {when}. Goodbye." if when else
                    "No problem at all. We'll call you back at a better time. Goodbye.")
        return decision, said

    def _farewell(self, cfg) -> str:
        return (cfg.farewell or "Thank you for calling. Goodbye.").strip()

    retry_line = ""                 # "Ask once more", waiting to be said (the Standard way)

    def _rebuttal(self):
        """The not-interested rebuttal (lead_campaign.Rebuttal) for this
        call, or None (inbound calls: they rang us)."""
        return None

    def _record_meeting(self, when: str, said: str) -> None:
        """A meeting request: on the Follow-ups page for the team."""
        follow_ups.add("meeting", "dial pad" if self.DIRECTION == "outbound" else "inbound call",
                       phone=self.caller_number if self.caller_number != "unknown" else "",
                       name=self.caller_name, when=when, said=said, ref=self.call_id)
        self.audit.event("meeting_request", when=when, said=said)
        _update_call(self.call_id, meeting_requested=when or "no time given")

    def _record_decision(self, outcome: str, heard: str, callback_when: str = "") -> None:
        """The other person has decided (see call_intents): keep the
        outcome, and put the number on the Do Not Call list if they asked."""
        self.outcome = outcome
        self.outcome_said = heard
        extra = {"callback_when": call_intents.callback_when(callback_when or heard)} if outcome == "callback" else {}
        self.callback_when = extra.get("callback_when", "")
        _update_call(self.call_id, outcome=outcome, outcome_said=heard, **extra)
        self.audit.event("decision", outcome=outcome, heard=heard)
        logger.info(f"{self.DIRECTION.title()} call {self.call_id[:8]}: {outcome} ({heard!r})")
        if outcome == "do_not_call":
            try:
                dnc.add(self.caller_number, "dial pad" if self.DIRECTION == "outbound" else "inbound call",
                        heard, self.call_id, self.caller_name)
            except ValueError:
                pass   # no caller number (anonymous)

    def _agent_prompt(self, greeting: str) -> str:
        """The Deepgram Voice Agent's instructions for this call."""
        who = self.caller_name or "the other person"
        if self.DIRECTION == "outbound":
            situation = (f"You are phoning {who} (you placed this call). You have already opened with: "
                         f"\"{greeting}\" Listen to their answer and carry on from there.")
            rebuttal = self._rebuttal()
            if rebuttal is not None:
                situation += "\n" + rebuttal.prompt_rule()
        else:
            situation = f"{self.caller_name or 'A caller'} phoned the company; you answer as its receptionist."
        # The Voice Agent takes deepgram_agent.PROMPT_MAX characters: the
        # knowledge is shortened to fit, so the rules and this call's
        # details are never cut off.
        return self._system_prompt(situation, deepgram_agent.PROMPT_MAX - len(deepgram_agent.CALL_RULES) - 100)

    def _voice_agent(self, greeting: str, transcript: list, deadline: float, link=None) -> str:
        """The conversation on the Deepgram Voice Agent (the Deepgram card):
        "done", "dropped" or "unavailable" (see deepgram_agent.converse).
        link: the connection opened while the phone rang."""
        prompt = link.prompt if link is not None else self._agent_prompt(greeting)
        turns = {"n": 0}

        def decide(text: str):
            turns["n"] += 1
            return self._decision(text, turns["n"], greeting)

        def on_outcome(outcome: str, heard: str, details: dict) -> None:
            # The LLM's own "completed" / "end_call" is a normal goodbye, not a decision.
            if details.get("by") != "guardrails" and outcome in ("completed", "end_call"):
                return
            self._record_decision(outcome, heard, details.get("callback_when") or "")

        def before_end(outcome: str, heard: str) -> str:
            # The LLM ending on a first "not interested": the retry comes first.
            rebuttal = self._rebuttal()
            hold = rebuttal.hold_end(outcome, heard) if rebuttal is not None else ""
            if hold:
                self.audit.event("not_interested_rebuttal", step="retry", heard=heard, by="end_call held")
            return hold

        def lookup(question: str) -> str:
            # Company details (address, contact, hours, services) first, as in chat.
            hit = self.agent._company_fact(self.conv_id, question) or self.agent._kb_lookup(question)
            return hit[0] if hit else ""

        return deepgram_agent.converse(
            self, prompt=prompt, greeting=greeting, transcript=transcript,
            save=lambda: _update_call(self.call_id, transcript=transcript), user_role="caller",
            decide=decide, on_outcome=on_outcome, lookup=lookup, deadline=deadline,
            should_stop=lambda: self.hangup_requested or bool(self.transfer_request), link=link,
            on_meeting=self._record_meeting, on_transfer=self._transfer_check, wants_transfer=self._wants_person,
            on_message=lambda msg, number: self._take_message(msg, number), before_end=before_end)

    def _adapt(self, reply: str) -> str:
        """Hook: reword a reply for this kind of call (inbound: as is)."""
        return reply

    def _ask(self, text: str) -> str:
        """The agent's reply to the caller (run on the main event loop)."""
        future = asyncio.run_coroutine_threadsafe(self.agent.process_message(self.conv_id, text), self.loop)
        return (future.result(timeout=60).message or "").strip()

    def _connect(self) -> bool:
        """Inbound: answer the ringing call. Returns True once connected."""
        self.call.answer()
        return True

    def run(self) -> None:
        cfg = self.agent.get_config()
        greeting = call_rules.with_notices(self._greeting(cfg))   # AI disclosure, recording notice
        farewell = self._farewell(cfg)
        transcript: list = []
        outgoing = self.DIRECTION == "outbound"
        record = {"id": self.call_id, "direction": self.DIRECTION, "caller_number": self.caller_number,
                  "caller_name": self.caller_name, "extension": self.inbound.get("extension"),
                  "status": "dialing" if outgoing else "ringing", "started_at": _now(),
                  "answered_at": None, "ended_at": None, "transcript": transcript, "error": None,
                  "audit_dir": self.audit.dir.name,
                  "agent_id": (self.out_agent or {}).get("id"), "agent_name": (self.out_agent or {}).get("name")}
        _add_call(record)
        _live[self.call_id] = self
        self.transcript = transcript
        self.save_transcript = lambda: _update_call(self.call_id, transcript=transcript)
        self.save_fields = lambda **changes: _update_call(self.call_id, **changes)
        logger.info(f"{self.DIRECTION.title()}: call {'to' if outgoing else 'from'} {self.caller_number} {self.caller_name!r}")
        final = "failed"
        link = None
        try:
            # The Deepgram card: connect while the phone rings, so the
            # greeting plays the moment the call is answered.
            link = deepgram_agent.open_link(self, self._agent_prompt(greeting), greeting)
            whisper_model()
            if not self._connect():
                final = "no_answer"
                return
            self.audit.answered()
            self.clock = time.time()
            self.answered_at = self.clock
            _update_call(self.call_id, status="in_progress", answered_at=_now())
            self.whisper_prompt = (f"A caller phones {cfg.company_name} and asks the receptionist about the company, "
                                   "its services, prices, opening hours, appointments and jobs.")
            # The agent knows it has already greeted the caller.
            self.agent.conversation_history[self.conv_id] = [
                {"role": "system", "content": self._system_prompt()},
                {"role": "assistant", "content": greeting},
            ]
            # Call Rules: the longest any call may last (one setting for all calls).
            deadline = time.time() + 60 * int(call_rules.get()["max_call_minutes"])

            def turn(text: str, end: bool = False):
                if end:
                    self.ending = True
                if not self._answered():
                    return None
                transcript.append({"role": "agent", "text": text})
                _update_call(self.call_id, transcript=transcript)
                barge = self.say(text, interruptible=not end)
                if barge:
                    transcript[-1]["interrupted"] = True
                return barge

            # The Deepgram card: Deepgram hears, thinks and speaks; the
            # Standard pipeline below only runs when it can't be reached.
            how = (self._voice_agent(greeting, transcript, deadline, link)
                   if link is not None or deepgram_agent.enabled() else "unavailable")
            agent_done = how == "done"
            if how == "dropped" and self._answered() and not self.hangup_requested:
                # Carry on the Standard way, with what was said so far.
                self.agent.conversation_history[self.conv_id] += [
                    {"role": "assistant" if t["role"] == "agent" else "user", "content": t["text"]}
                    for t in transcript[1:]]
                barge = turn("Sorry, the line dropped for a moment. Could you say that again?")
            else:
                barge = None if agent_done else turn(greeting)
            silent, unclear, turn_no = 0, 0, 0
            while not agent_done and self._answered() and not self.hangup_requested and not self.transfer_request:
                heard = self.listen(barge)
                barge = None
                if not self._answered() or self.hangup_requested or self.transfer_request:
                    break
                if not heard:
                    silent += 1
                    if silent >= SILENT_TURNS:
                        turn("I can't hear anything, so I'll end the call now. " + farewell, end=True)
                        break
                    barge = turn("Are you still there? How can I help you?" if silent == 1 else
                                 "Sorry, I can't hear you. Could you speak a little louder?")
                    continue
                silent = 0
                if self.unclear and unclear < 2:
                    unclear += 1
                    transcript.append({"role": "caller", "text": heard, "unclear": True})
                    barge = turn("Sorry, I didn't quite catch that. Could you say it again?")
                    continue
                unclear = 0
                turn_no += 1
                transcript.append({"role": "caller", "text": heard})
                decided = self._decision(heard, turn_no, greeting)
                if decided:
                    outcome, said = decided
                    self._record_decision(outcome, heard)
                    if outcome == "voicemail":
                        self.leave_voicemail(said, detected_by="greeting words")   # after the greeting and beep
                    elif outcome == "unreachable":
                        self.ending = True
                        self.note("Carrier announcement: the number can't be reached right now.")
                    elif said:
                        turn(said, end=True)
                    break
                if self.retry_line:
                    barge, self.retry_line = turn(self.retry_line), ""
                    continue
                if _GOODBYE.search(heard):
                    turn(farewell, end=True)
                    break
                if time.time() > deadline:
                    turn("I'm afraid we've reached the time limit for this call. " + farewell, end=True)
                    break
                if not self._answered() or self.hangup_requested:
                    break
                if self._wants_person(heard):
                    self._put_through(turn)
                    break
                if self._transfer_on_interest() and self._is_interested(heard, turn_no, greeting):
                    self._record_decision("interested", heard)
                    self._put_through(turn, line="Wonderful! Let me put you through to one of my colleagues, who can "
                                                 "take you through the next steps. Please hold the line.")
                    break
                # "Can you schedule a meeting with the recruiter?": ask when, pass it on.
                meet = follow_ups.meeting_reply(self.meeting_state, heard, self._record_meeting)
                if meet:
                    if not meet.endswith("?"):
                        meet += " Is there anything else I can help you with?"
                    self.agent.conversation_history.setdefault(self.conv_id, []).extend(
                        [{"role": "user", "content": heard}, {"role": "assistant", "content": meet}])
                    barge = turn(meet)
                    continue
                reply = self._ask(heard) or "Sorry, could you say that again?"
                if not self._answered() or self.hangup_requested:
                    break
                end = reply.lower() == (cfg.farewell or "").strip().lower() or reply.lower() == farewell.lower() \
                    or bool(re.search(r"\b(goodbye|have a (wonderful|great|nice|good) day)\W*$", reply, re.I))
                reply = self._adapt(reply)
                barge = turn(reply, end=end)
                if end:
                    break
            # They asked the Voice Agent for a person, and it told them to hold.
            if self.caller_transfer and not self.transfer_request and self._answered() and not self.hangup_requested:
                self._put_through(turn, line=None)
            elif agent_done and getattr(self, "outcome", None) == "voicemail" and self._answered():
                self.leave_voicemail(self._voicemail_line(), detected_by="greeting words (voice agent)")
            elif agent_done and getattr(self, "outcome", None) == "unreachable":
                self.note("Carrier announcement: the number can't be reached right now.")
            # The dashboard's Transfer button (stops the Voice Agent / the loop above).
            elif (agent_done and not self.transfer_request and getattr(self, "outcome", None) == "interested"
                    and self._transfer_on_interest() and self._answered() and not self.hangup_requested):
                self._put_through(turn, line=None)    # the Voice Agent has told them to hold
            if self.transfer_request and self._answered() and not self.hangup_requested:
                request, self.transfer_request = self.transfer_request, None
                try:
                    self._put_through(turn, request)
                except ValueError as e:
                    logger.warning(f"Call {self.call_id[:8]}: transfer not possible: {e}")
                    _update_call(self.call_id, transfer={"status": "failed", "reason": str(e)})
            final = "completed"
        except Exception as e:
            logger.warning(f"{self.DIRECTION.title()} call {self.call_id[:8]} failed: {e}")
            self.audit.event("error", error=str(e))
            _update_call(self.call_id, error=str(e))
        finally:
            if link is not None:
                link.close()           # not answered, or the call is over
            _live.pop(self.call_id, None)
            if self._answered():
                try:
                    time.sleep(0.5)
                    self.we_hung_up = True
                    self.call.hangup()
                except Exception:
                    pass
            if self.hangup_requested:
                self.we_hung_up = True
                if final == "no_answer":
                    final = "cancelled"
            if self.call is not None and self.audit.inbound:
                quality = self.line_quality()
                self.audit.event("line_quality", **quality)
                if quality.get("missing_audio_pct", 0) > 5:
                    logger.warning(f"Call {self.call_id[:8]}: poor line, {quality['missing_audio_pct']}% of the "
                                   "caller's audio was lost on the way (network packet loss)")
            bye_at = getattr(self.call, "bye_at", None)
            if bye_at:
                self.audit.event("bye_received", stopped_after_seconds=round(time.time() - bye_at, 2))
            self.audit.event("call_ended", by="agent" if self.we_hung_up else "caller", result=final)
            self.audit.save()
            try:
                self.agent.end_call(self.conv_id)
            except Exception:
                pass
            outcome = getattr(self, "outcome", None)
            if final == "completed" and outcome:
                final = "voicemail" if outcome == "voicemail" else call_intents.STATUS_FOR.get(outcome, final)
            elif final == "completed" and not self.we_hung_up and not self.ending and not self.hangup_requested:
                final = "hung_up"          # the other person put the phone down mid-conversation
                self.audit.event("hung_up", by="caller")
            said = next((t.get("text", "") for t in reversed(transcript or []) if t.get("role") not in ("agent", "system")), "")
            call_rules.after_call(self.caller_number, final, self.call_id, self.caller_name, said,
                                  "dial pad" if self.DIRECTION == "outbound" else "inbound call")
            _update_call(self.call_id, status=final, ended_at=_now(), transcript=transcript,
                         ended_by="agent" if self.we_hung_up else "caller")
            if self.DIRECTION == "outbound" or final == "callback":
                # A callback request or an answering machine: dialled again later
                # (inbound: "call me back tomorrow at 10").
                try:
                    follow_ups.after_dialed_call(self.call_id, self.caller_number, self.caller_name, final,
                                                 getattr(self, "callback_when", ""),
                                                 getattr(self, "outcome_said", "") or said,
                                                 source="dial pad" if self.DIRECTION == "outbound" else "inbound call")
                except Exception as e:
                    logger.warning(f"Call {self.call_id[:8]}: follow-up not recorded: {e}")
            logger.info(f"{self.DIRECTION.title()}: call with {self.caller_number} ended ({final})")

    def request_hangup(self) -> None:
        """The dashboard's Hang up button: stop ringing or end the conversation."""
        from pyVoIP.VoIP import CallState
        self.hangup_requested = True
        call = self.call
        if call is None:
            self.audit.event("hangup_pressed", while_state="placing the call")
            return
        try:
            if call.state == CallState.ANSWERED:
                self.audit.event("hangup_pressed", while_state="connected")
                call.hangup()                 # BYE
            elif call.state in (CallState.DIALING, CallState.RINGING):
                if self.DIRECTION == "outbound":
                    self.audit.event("hangup_pressed", while_state=str(call.state))
                    cancel_invite(call, on_result=lambda r: self.audit.event("cancel_result", result=r))
                else:
                    call.deny()
        except Exception as e:
            logger.warning(f"Call {self.call_id[:8]}: hang up failed: {e}")
            self.audit.event("hangup_failed", error=str(e), state=str(call.state))


class DialedCallSession(InboundCallSession):
    """The Make Outbound Call dial pad: the agent phones a number over the SIP
    Account and holds the same receptionist conversation as an inbound call."""

    DIRECTION = "outbound"
    AUDIT_FIRST_EVENT = "dialing"

    def __init__(self, settings: dict, number: str, name: str, loop: asyncio.AbstractEventLoop, agent,
                 opening: str = "", out_agent: Optional[dict] = None):
        super().__init__(settings, None, loop, agent, number=number, name=name)
        self.dial = dial_target(number, settings)
        self.opening = (opening or "").strip()
        self.out_agent = out_agent

    def _greeting(self, cfg) -> str:
        """We are phoning them: say who is calling and why, then ask a
        question they can answer (not "how can I help you?")."""
        first = (self.caller_name.split() or [""])[0]
        text = self.opening or DEFAULT_DIAL_OPENING
        who = (self.out_agent or {}).get("name") or cfg.agent_name or "the assistant"
        out = (text.replace("{name}", first).replace("{agent}", who)
                   .replace("{company}", cfg.company_name or "our company"))
        # "Hello , this is" when no name was entered
        return re.sub(r"\s+([,.!?])", r"\1", re.sub(r"\s{2,}", " ", out)).strip()

    def _farewell(self, cfg) -> str:
        return f"Thank you for your time. Have a great day. Goodbye."

    _rebuttal_obj = None

    def _rebuttal(self):
        """Settings > Agent > Lead Generation, step 2 (the first campaign
        switched on): {name} is the first name typed on the dial pad."""
        if self._rebuttal_obj is None:
            from app.services import lead_campaign
            cfg = self.agent.get_config()
            first = (self.caller_name.split() or [""])[0]
            who = (self.out_agent or {}).get("name") or cfg.agent_name or ""

            def fill(text: str) -> str:
                if not first:            # "That's fine, {name}." -> "That's fine."
                    text = re.sub(r",?\s*\{name\}", "", text)
                return lead_campaign.fill(text, {"applicant": {"first_name": first}}, who, cfg.company_name or "")

            self._rebuttal_obj = lead_campaign.Rebuttal(lead_campaign.get(), fill)
        return self._rebuttal_obj

    DECISIONS = ("do_not_call", "abusive", "wrong_number", "not_interested", "end_call", "voicemail", "unreachable",
                 "callback")

    def _adapt(self, reply: str) -> str:
        # The receptionist's lines are written for people who rang us.
        reply = re.sub(r"\b(thank you|thanks) (so much )?for calling( [A-Z][\w&' ]*?)?([.!,])", r"Thank you for your time\4", reply, flags=re.I)
        return re.sub(r"\bfor calling\b", "for your time", reply, flags=re.I)

    def _connect(self) -> bool:
        from pyVoIP.VoIP import CallState
        phone = sip_phone.ensure(self.settings["credentials"]["sip"])
        self.call = phone.call(self.dial)
        _update_call(self.call_id, status="ringing")
        self.audit.event("ringing", dial=self.dial)
        deadline = time.time() + RING_TIMEOUT
        while self.call.state == CallState.DIALING and time.time() < deadline and not self.hangup_requested:
            time.sleep(0.2)
        if self.call.state == CallState.DIALING:
            # Nobody answered in time: stop it ringing at the other end.
            try:
                cancel_invite(self.call, on_result=lambda r: self.audit.event("cancel_result", result=r))
            except Exception as e:
                logger.warning(f"Dial {self.call_id[:8]}: could not cancel the ringing call: {e}")
            if not self.hangup_requested:
                self.call.sip_reason = "No answer"
        if self.call.state == CallState.ANSWERED and self.hangup_requested:
            # Answered just as Hang up was pressed: end it straight away.
            try:
                self.call.hangup()
            except Exception:
                pass
        if self.call.state != CallState.ANSWERED or self.hangup_requested:
            reason = getattr(self.call, "sip_reason", "") or ""
            self.audit.event("not_answered", state=str(self.call.state), reason=reason)
            if reason and reason != "Cancelled":
                _update_call(self.call_id, reason=reason)
            return False
        return True


_live: dict = {}   # call id -> session, while the call is going on


DEFAULT_DIAL_OPENING = ("Hello {name}, this is {agent} calling from {company}. I'm an AI assistant, and I'm "
                        "calling about job opportunities with us. Are you currently looking for a new role?")


def dial(number: str, name: str, agent, loop: asyncio.AbstractEventLoop, opening: str = "",
         agent_id: str = "") -> str:
    """Place a call from the dial pad in the background; returns its id.
    `agent_id`: the Outbound Agent making it (its name, and its live-agent
    extensions when they ask for a person); "" = the Agent Setup name."""
    settings = telephony.load_settings()
    if settings.get("provider") != "sip":
        raise SipError("The dial pad calls through the SIP / VoIP Account: choose SIP as the provider in Agent Setup.")
    missing = telephony.missing_settings(settings)
    if missing:
        raise SipError("The SIP Account is not set up yet: missing " + ", ".join(missing))
    never = call_rules.refused(number, settings)
    if never:
        raise SipError(never)
    listed = dnc.get(number)
    if listed:
        raise SipError(f"{number} is on the Do Not Call list (they asked not to be called on "
                       f"{(listed.get('added_at') or '')[:10]}). Remove it from the list first if they have agreed to be called.")
    blocked = call_rules.check(number)
    if blocked:
        raise SipError(blocked[1] + " (Settings › GuardRails › Call Rules)")
    from app.services import outbound
    lines = max(1, int(settings.get("max_concurrent_calls") or 1))
    if outbound.active_job_calls() + outbound.dial_pad_calls() >= lines:
        raise SipError(f"All {lines} call line{'s are' if lines != 1 else ' is'} in use (job calls and dial-pad calls "
                       "together, Settings › Calling › max concurrent calls). Try again when a call ends.")
    out_agent = None
    if agent_id:
        from app.services import outbound_agents
        out_agent, why = outbound_agents.pick_agent(agent_id, by_hand=True)
        if not out_agent:
            raise SipError(why + " (Settings › Agent › Agents Setup)")
    call_rules.note_call(number)
    session = DialedCallSession(settings, number, name, loop, agent, opening=opening, out_agent=out_agent)
    threading.Thread(target=session.run, daemon=True, name=f"dial-{session.call_id[:8]}").start()
    return session.call_id


def transfer(call_id: str, request: dict) -> str:
    """The Transfer button on a live call: {"ext_id": ...}, {"target":
    "205"} or {} (the next free extension of the call's agent)."""
    session = _live.get(call_id)
    if not session:
        raise LookupError("That call is not in progress")
    req = {k: str(request.get(k) or "").strip() for k in ("ext_id", "target") if request.get(k)}
    return session.request_transfer(req)


def hangup(call_id: str) -> bool:
    session = _live.get(call_id)
    if not session:
        return False
    session.request_hangup()
    return True


inbound_line = InboundLine()
