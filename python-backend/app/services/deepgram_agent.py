"""
Phone calls on the Deepgram Voice Agent API (the "Deepgram" card in
Settings > Agent > Voice).

One websocket to Deepgram carries the whole conversation: the caller's
audio goes up, Deepgram hears it (Nova-3), an LLM that Deepgram runs and
bills thinks of the answer, and the answer comes back as speech (Aura-2),
8 kHz u-law, the phone line's own format. Deepgram also notices when the
caller talks over the agent (barge-in): the agent's queued audio is then
dropped at once.

What stays on this PC:
- the agent's instructions and knowledge (Agent Setup), sent as the prompt
- client-side functions the LLM calls: end_call (with the outcome:
  interested, not interested, call back, do not call, ...) and
  lookup_company_info (the knowledge base search)
- the guardrails: every caller sentence still goes through call_intents
  (do not call, wrong number, ...), so the outcome, the Do Not Call list
  and Call Rules work exactly as on the Standard card
- the transcript, the call audit and the call lists

The sip_dialer call sessions call converse() once the call is answered;
when Deepgram can't be reached (no key, rejected key, no internet), it
returns "unavailable" before anything is said and the call carries on the
Standard way, and "dropped" when the connection broke mid-call.
"""

import audioop
import json
import re
import threading
import time
from typing import Callable, Optional

from loguru import logger

from app.services import fillers, spoken_numbers, voice

AGENT_URL = "wss://agent.deepgram.com/v1/agent/converse"
CONNECT_TIMEOUT = 8.0       # seconds to connect and have the settings accepted
PLAY_AHEAD = 0.3            # seconds of agent audio queued on the line ahead of time
END_GRACE = 12.0            # longest wait for the goodbye after the call is to end
IDLE_PROMPT = 20.0          # seconds of silence before "are you still there?" (Agent Setup's Silence Timeout wins)
IDLE_END = 15.0             # ...and after that, before the agent hangs up
PROMPT_MAX = 24000          # characters of instructions sent to the LLM

OUTCOMES = {
    "interested": "they want to go ahead / are interested",
    "not_interested": "they are not interested",
    "not_qualified": "they don't meet the role's screening requirements (only when record_screening_answer says so)",
    "callback": "they asked to be called back later",
    "do_not_call": "they asked never to be called again / to be removed from the list",
    "wrong_number": "wrong person or wrong number",
    "voicemail": "an answering machine or voicemail answered",
    "abusive": "the caller was abusive",
    "end_call": "they want to end the call / have to go",
    "completed": "the conversation simply finished (questions answered, nothing else to do)",
}

CALL_RULES = """

PHONE CALL RULES (this is a live phone call, everything you write is spoken aloud):
- Speak naturally in short sentences, one or two at a time. No lists, markdown, emojis or URLs.
- Say numbers, prices and times the way a person says them.
- If you did not understand the caller, politely ask them to repeat.
- People often say "hello?" as they pick up, while your opening is still playing; they still hear the whole
  opening. Don't repeat the opening or ask if they can hear you: reply with at most a few words, such as
  "Hi there!", and let them answer the opening's question.
- For company facts you are unsure of, call lookup_company_info first. Never invent facts.
- When the conversation is over (the caller says goodbye, has decided, asks you to stop, or it is a voicemail),
  call end_call with the outcome, then say one short polite goodbye. Do not keep talking after that.
- If they ask not to be called again, apologise, confirm they will not be called again, and call end_call
  with outcome do_not_call.
- If they ask for a meeting, appointment or interview: ask what day and time suits them, call request_meeting,
  then tell them the recruitment team will contact them to confirm it. Never say it is booked.
- If they ask to be called back later: ask when (if they didn't say), then call end_call with outcome callback
  and callback_when.
- If they ask to speak to a real person, a human, a live agent, a manager, a recruiter or to be transferred:
  call transfer_call straight away and follow what it returns. Never say you can't transfer them. When it
  goes ahead, tell them warmly that you are connecting them and to stay on the line; never go quiet without
  telling them what is happening.
- Sound like an experienced professional: acknowledge what they said, answer clearly, one question at a time,
  use their name naturally, stay calm and courteous, and always say what happens next.
- If they want to leave a message for the team: let them say it, then call take_message with it.
- An answering machine or voicemail greeting: call end_call with outcome voicemail straight away and say
  nothing (the voicemail message is left for you).
"""


CALLER_VOICE_RMS = 250      # loudness (16-bit RMS) that counts as the caller talking (as sip_dialer.BARGE_IN_RMS)
_speed_ok = {"ok": True}    # False once Deepgram refused the speak speed: settings are then sent without it


def _refuses_speed(why: str) -> bool:
    return "speed" in (why or "").lower()


TRANSFER_BACKUP_WAIT = 3.0   # seconds after "put me through" before we transfer if the LLM hasn't
TRANSFER_LINE = ("Of course. I'm connecting you to one of my colleagues now, "
                 "please stay on the line for just a moment.")
# As sip_dialer.HOLD_LINE_RE: the caller has been told to hold.
_HOLD_LINE = re.compile(r"\b(hold the line|please hold|stay on the line|put(ting)? you through|"
                        r"connect(ing)? you|transfer(ring)? you)\b", re.I)


def enabled() -> bool:
    return voice.agent_active()


def _functions(extra: Optional[list] = None) -> list:
    return list(extra or []) + [
        {"name": "end_call",
         "description": "End the phone call. Call it when the conversation is over, with what was decided. "
                        "After it returns, say one short goodbye.",
         "parameters": {"type": "object", "properties": {
             "outcome": {"type": "string", "enum": list(OUTCOMES),
                         "description": "; ".join(f"{k}: {v}" for k, v in OUTCOMES.items())},
             "callback_when": {"type": "string", "description": "for callback: when they asked to be called, in their words"},
             "reason": {"type": "string", "description": "a few words on why"}},
             "required": ["outcome"]}},
        {"name": "request_meeting",
         "description": "Pass a request for a meeting, appointment or interview with the recruitment team to the team. "
                        "Ask what day and time suits them first. The team confirms it with them later; you cannot "
                        "book it yourself.",
         "parameters": {"type": "object", "properties": {
             "when": {"type": "string", "description": "the day and time they asked for, in their words"},
             "notes": {"type": "string", "description": "what the meeting is about, in a few words"}},
             "required": ["when"]}},
        {"name": "save_referral",
         "description": "Save a person the caller refers to the company (a friend or contact who may want work). "
                        "Ask for their name and phone number first.",
         "parameters": {"type": "object", "properties": {
             "name": {"type": "string", "description": "the referred person's name"},
             "phone": {"type": "string", "description": "the referred person's phone number, as digits"}},
             "required": ["name", "phone"]}},
        {"name": "transfer_call",
         "description": "Put the caller through to a live person (a colleague, human agent, manager or recruiter). "
                        "Call it as soon as they ask for a person or to be transferred. It returns what to say.",
         "parameters": {"type": "object", "properties": {
             "reason": {"type": "string", "description": "who they asked for or why, in a few words"}}}},
        {"name": "take_message",
         "description": "Pass the caller's message on to the team (for example when nobody can take a transfer). "
                        "Let them say the whole message first.",
         "parameters": {"type": "object", "properties": {
             "message": {"type": "string", "description": "the message, in their words"},
             "callback_number": {"type": "string", "description": "a number to call them back on, if they gave one"}},
             "required": ["message"]}},
        {"name": "lookup_company_info",
         "description": "Search the company's knowledge base (services, prices, hours, address, policies, roles) "
                        "for the caller's question. Returns the passage found, or nothing.",
         "parameters": {"type": "object", "properties": {
             "question": {"type": "string", "description": "the caller's question"}},
             "required": ["question"]}},
    ]


def _filler_rule(s: dict) -> str:
    """Settings > Voice > Pace > Natural fillers, for the Voice Agent's LLM."""
    rule = fillers.VOICE_AGENT_RULE.get(fillers.level(s))
    return "\n" + rule if rule else ""


def settings_message(prompt: str, greeting: str, s: Optional[dict] = None, functions: Optional[list] = None) -> dict:
    s = s or voice.get_settings(fresh=True)
    dg = s["deepgram"]
    provider = dg.get("agent_llm_provider") or "open_ai"
    think = {"provider": {"type": provider, "model": dg.get("agent_llm_model") or "gpt-4o-mini"},
             "prompt": prompt[:PROMPT_MAX - len(CALL_RULES) - 600] + CALL_RULES + _filler_rule(s),
             "functions": _functions(functions)}
    try:
        think["provider"]["temperature"] = max(0.0, min(1.0, float(dg.get("agent_temperature") or 0.5)))
    except ValueError:
        pass
    stt = dg.get("stt_model") or "nova-3"
    listen = {"type": "deepgram", "model": stt}
    if not stt.startswith("flux"):
        listen["smart_format"] = True      # numbers as digits for the LLM and the transcript (not allowed with Flux)
    agent = {"language": (s.get("language") or "en")[:5],
             "listen": {"provider": listen},
             "think": think,
             "speak": {"provider": {"type": "deepgram", "model": dg.get("tts_voice") or "aura-2-thalia-en"}}}
    rate = voice.speaking_rate(s)
    if rate != 1.0 and _speed_ok["ok"]:
        agent["speak"]["provider"]["speed"] = rate     # 0.7-1.5 on Aura-2; 1 = the voice's own pace
    if greeting:
        agent["greeting"] = greeting
    return {"type": "Settings",
            "audio": {"input": {"encoding": "linear16", "sample_rate": 8000},
                      "output": {"encoding": "mulaw", "sample_rate": 8000, "container": "none"}},
            "agent": agent}


def _connect(key: str):
    from websockets.sync.client import connect
    return connect(AGENT_URL, additional_headers={"Authorization": f"Token {key}"},
                   open_timeout=CONNECT_TIMEOUT, close_timeout=2, max_size=None)


def test() -> dict:
    """Connect, send the settings and wait for Deepgram to accept them."""
    s = voice.get_settings(fresh=True)
    key = voice.api_key("deepgram", s)
    if not key:
        return {"ok": False, "message": "Add a Deepgram API key first."}
    t = time.time()
    try:
        ws = _connect(key)
    except Exception as e:
        return {"ok": False, "message": _connect_error(e, key)}
    try:
        ws.send(json.dumps(settings_message("You are a helpful receptionist.", "", s)))
        deadline = time.time() + CONNECT_TIMEOUT
        while time.time() < deadline:
            msg = ws.recv(timeout=max(0.1, deadline - time.time()))
            if isinstance(msg, bytes):
                continue
            data = json.loads(msg)
            if data.get("type") == "SettingsApplied":
                dg = s["deepgram"]
                return {"ok": True, "message": f"Deepgram Voice Agent is ready ({dg.get('agent_llm_model')} via "
                                               f"{dg.get('agent_llm_provider')}, voice {dg.get('tts_voice')}) "
                                               f"in {time.time() - t:.1f}s."}
            if data.get("type") == "Error":
                why = str(data.get("description") or data)
                if _speed_ok["ok"] and _refuses_speed(why) and voice.speaking_rate(s) != 1.0:
                    _speed_ok["ok"] = False          # speak at the voice's own pace from now on
                    ws.close()
                    return test()
                return {"ok": False, "message": f"Deepgram refused the settings: {why}"}
        return {"ok": False, "message": "Deepgram did not answer in time."}
    except Exception as e:
        return {"ok": False, "message": f"Deepgram Voice Agent failed: {e}"}
    finally:
        try:
            ws.close()
        except Exception:
            pass


def _connect_error(e: Exception, key: str) -> str:
    text = str(e)
    if "401" in text or "403" in text:
        voice.mark_rejected("deepgram", key)
        return "Deepgram rejected the API key."
    return f"Could not reach the Deepgram Voice Agent: {text[:200]}"


class Link:
    """The websocket to the Deepgram Voice Agent, opened while the phone
    rings so the greeting is ready the moment the call is answered (before
    this, the caller waited 1.5-3 s in silence, said "hello?", and that
    "hello" cut the greeting off).

    Audio Deepgram sends is kept in `out` until converse() plays it; other
    messages wait in `pending` until converse() takes them over."""

    KEEPALIVE = 4.0

    def __init__(self, call_id: str, audit, prompt: str, greeting: str, functions: Optional[list] = None):
        self.call_id, self.audit = call_id, audit
        self.prompt, self.greeting = prompt, greeting
        self.functions = functions or []      # extra functions for the LLM (e.g. screening)
        self.lock = threading.Lock()
        self.out = bytearray()             # agent audio not yet on the line
        self.pending: list = []            # messages before converse() takes over
        self.handler: Optional[Callable[[dict], None]] = None
        self.ready = threading.Event()     # settings accepted, or failed
        self.failed = ""
        self.closed = False
        self.ws = None
        self.settings = voice.get_settings(fresh=True)
        self.started = time.time()

    @classmethod
    def open(cls, call_id: str, audit, prompt: str, greeting: str, functions: Optional[list] = None) -> "Link":
        """Start connecting in the background; returns at once."""
        link = cls(call_id, audit, prompt, greeting, functions)
        threading.Thread(target=link._run, daemon=True, name=f"dg-agent-{call_id[:8]}").start()
        return link

    def send_json(self, data: dict) -> None:
        try:
            if self.ws is not None:
                self.ws.send(json.dumps(data))
        except Exception:
            pass

    def send_audio(self, pcm16: bytes) -> None:
        try:
            if self.ws is not None:
                self.ws.send(pcm16)
        except Exception:
            pass

    def close(self) -> None:
        self.closed = True
        try:
            if self.ws is not None:
                self.ws.close()
        except Exception:
            pass

    def bind(self, handler: Callable[[dict], None]) -> None:
        """converse() takes over: the messages so far, then every new one."""
        with self.lock:
            waiting, self.pending = self.pending, []
            self.handler = handler
        for data in waiting:
            self._dispatch(handler, data)

    def _dispatch(self, handler, data: dict) -> None:
        try:
            handler(data)
        except Exception as e:     # one bad message must not end the call
            logger.warning(f"Call {self.call_id[:8]}: Voice Agent message not handled: {e}")

    def _keepalive(self) -> None:
        # Until the call is answered no audio is sent: keep the connection open.
        while not self.closed and self.handler is None:
            time.sleep(self.KEEPALIVE)
            if self.handler is None and not self.closed:
                self.send_json({"type": "KeepAlive"})

    def _run(self) -> None:
        key = voice.api_key("deepgram", self.settings)
        try:
            self.ws = _connect(key)
            self.ws.send(json.dumps(settings_message(self.prompt, self.greeting, self.settings, self.functions)))
        except Exception as e:
            self.failed = _connect_error(e, key)
            self.closed = True
            self.ready.set()
            return
        threading.Thread(target=self._keepalive, daemon=True, name=f"dg-keepalive-{self.call_id[:8]}").start()
        try:
            while True:
                msg = self.ws.recv()
                if isinstance(msg, bytes):
                    with self.lock:
                        self.out += msg
                    continue
                data = json.loads(msg)
                kind = data.get("type")
                if kind == "SettingsApplied":
                    self.ready.set()
                elif kind == "Error" and not self.ready.is_set():
                    self.failed = data.get("description") or data.get("message") or str(data)
                    if _refuses_speed(self.failed):
                        _speed_ok["ok"] = False      # this call goes the Standard way; the next ones work
                    self.ready.set()
                with self.lock:
                    handler = self.handler
                    if handler is None:
                        self.pending.append(data)
                if handler is not None:
                    self._dispatch(handler, data)
        except Exception as e:
            if not self.closed:
                self.audit.event("voice_agent_closed", reason=str(e)[:200])
        finally:
            self.closed = True
            self.ready.set()


def open_link(session, prompt: str, greeting: str, functions: Optional[list] = None) -> Optional[Link]:
    """Connect to the Voice Agent before the call is answered (the Deepgram
    card only; None otherwise)."""
    if not enabled():
        return None
    try:
        return Link.open(session.call_id, session.audit, prompt, greeting, functions)
    except Exception as e:
        logger.warning(f"Call {session.call_id[:8]}: Voice Agent pre-connect failed: {e}")
        return None


def converse(session, *, prompt: str, greeting: str, transcript: list, save: Callable[[], None],
             user_role: str = "caller", decide: Optional[Callable[[str], Optional[tuple]]] = None,
             on_outcome: Optional[Callable[[str, str, dict], None]] = None,
             lookup: Optional[Callable[[str], str]] = None,
             deadline: Optional[float] = None, should_stop: Callable[[], bool] = lambda: False,
             link: Optional[Link] = None, on_meeting: Optional[Callable[[str, str], None]] = None,
             on_referral: Optional[Callable[[str, str, str], str]] = None,
             on_transfer: Optional[Callable[[str], str]] = None,
             wants_transfer: Optional[Callable[[str], bool]] = None,
             on_message: Optional[Callable[[str, str], None]] = None,
             functions: Optional[list] = None,
             on_function_call: Optional[Callable[[str, dict], str]] = None,
             before_end: Optional[Callable[[str, str], str]] = None) -> str:
    """Hold the call's conversation on the Deepgram Voice Agent.

    session: the sip_dialer call session (its line, clock and audit).
    link: the connection opened while the phone rang (open_link); without
      one it is opened now.
    decide(text) -> (outcome, words) | None: the guardrails on each caller
      sentence (call_intents); a decision ends the call after the agent's reply.
    on_outcome(outcome, heard, details): record what was decided.
    lookup(question) -> str: the knowledge base search.
    on_transfer(reason) -> "" when the caller is put through (the call loop
      stops once the agent has told them to hold; session.caller_transfer is
      set), else why nobody can take it (the agent offers a callback or a message).
    wants_transfer(text) -> bool: they asked for a person (a backup for when
      the LLM doesn't call transfer_call).
    on_message(message, number): a message for the team.
    functions / on_function_call(name, args) -> str: extra functions for the
      LLM (screening on job calls) and what each call returns to it.
    before_end(outcome, last_heard) -> str: the LLM called end_call; a
      non-empty answer keeps the call going and is sent back to the LLM
      instead (the not-interested retry it skipped).
    Returns "done", "unavailable" (nothing said: use the Standard way) or
    "dropped" (the connection broke mid-call)."""
    audit = session.audit
    if link is None:
        link = Link.open(session.call_id, audit, prompt, greeting, functions)
    link.ready.wait(CONNECT_TIMEOUT)
    if link.failed or not link.ready.is_set() or (link.closed and not link.out):
        why = link.failed or "no answer from Deepgram"
        logger.warning(f"Call {session.call_id[:8]}: Deepgram Voice Agent not started ({why}); "
                       "using the Standard voice pipeline")
        audit.event("voice_agent_unavailable", error=why)
        link.close()
        return "unavailable"

    s = link.settings
    # Agent Setup > Call Parameters: Silence Timeout and Allow Barge-in.
    from app.services import call_rules
    behavior = call_rules.agent_behavior()
    idle_prompt = float(behavior["silence_timeout"])
    last_user = {"text": ""}
    outcome_box = {"outcome": None}
    st = {"end_at": None, "audio_done_at": 0.0, "agent_started_at": 0.0, "last_activity": time.time(),
          "idle_prompted": False,
          # The opening plays to the end: a "hello?" as they pick up must not cut it off.
          "protect": bool(greeting), "greeting_done": False,
          "transfer": False, "want_transfer_at": None, "stop_now": False}

    def decided(outcome: str, heard: str, details: dict) -> None:
        if outcome_box["outcome"] is None or outcome_box["outcome"] in ("completed", "end_call"):
            outcome_box["outcome"] = outcome
            if on_outcome:
                on_outcome(outcome, heard, details)
        if outcome in ("voicemail", "unreachable"):
            st["stop_now"] = True       # the session leaves the voicemail message itself (none on a carrier message)
        if st["end_at"] is None:
            st["end_at"] = time.time()
            session.ending = True

    def transfer(reason: str) -> str:
        """Put them through (see on_transfer): "" or why not."""
        if st["transfer"]:
            return ""
        st["want_transfer_at"] = None
        why = on_transfer(reason) if on_transfer else "live-agent transfer isn't set up for this call"
        if why:
            audit.event("transfer_not_possible", reason=why)
            return why
        st["transfer"] = True
        session.caller_transfer = True
        if st["end_at"] is None:
            st["end_at"] = time.time()
            session.ending = True
        return ""

    def on_function(fn: dict) -> None:
        name = fn.get("name")
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {}
        audit.event("voice_agent_function", function=name, arguments=args)
        if name == "end_call":
            outcome = args.get("outcome") if args.get("outcome") in OUTCOMES else "completed"
            hold = before_end(outcome, last_user["text"]) if before_end and st["end_at"] is None else ""
            if hold:
                audit.event("end_call_held", outcome=outcome, reason="the not-interested retry comes first")
                content = hold
            else:
                decided(outcome, last_user["text"], args)
                content = "The call will end now. Say one short, polite goodbye."
        elif name == "request_meeting":
            when = str(args.get("when") or "")
            try:
                if on_meeting:
                    notes = str(args.get("notes") or "").strip()
                    on_meeting(when, last_user["text"] + (f" ({notes})" if notes else ""))
                content = ("Passed to the recruitment team. Tell them the team will contact them to confirm the "
                           "meeting, then ask if there's anything else.")
            except Exception as e:
                logger.warning(f"Meeting request not recorded: {e}")
                content = "It could not be recorded: give them the company's contact details instead."
        elif name == "save_referral":
            try:
                content = on_referral(str(args.get("name") or ""), str(args.get("phone") or ""),
                                      last_user["text"]) if on_referral else "Referrals are not taken on this call."
            except Exception as e:
                logger.warning(f"Referral not recorded: {e}")
                content = "It could not be saved: ask them to call the office instead."
        elif name == "transfer_call":
            why = transfer(str(args.get("reason") or last_user["text"]))
            content = (f"Say exactly: \"{TRANSFER_LINE}\" Then say nothing more: the caller will hear a short "
                       "tone and ringing while the colleague picks up." if not why else
                       f"Nobody can take the call right now ({why}). Do not end the call. Apologise, tell them our "
                       "office hours, and ask if they'd like a colleague to call them back during those hours. If yes, "
                       "ask what day and time suits them; if they pick a time outside office hours, explain and ask "
                       "for one within them. Confirm the day and time back to them, then call end_call with outcome "
                       "callback and callback_when. If they'd rather leave a message, let them say it, then call "
                       "take_message. If they don't want either, tell them they can call back during office hours.")
        elif name == "take_message":
            msg = str(args.get("message") or "").strip()
            try:
                if on_message and msg:
                    on_message(msg, str(args.get("callback_number") or ""))
                    content = ("Passed on. Tell them a colleague will get back to them, ask if there's anything else, "
                               "and if not, call end_call with outcome completed.")
                else:
                    content = "Nothing to pass on: ask them what their message is."
            except Exception as e:
                logger.warning(f"Message not recorded: {e}")
                content = "It could not be saved: give them the company's contact details instead."
        elif name == "lookup_company_info":
            found = ""
            try:
                found = (lookup(str(args.get("question") or "")) if lookup else "") or ""
            except Exception as e:
                logger.warning(f"Knowledge lookup failed: {e}")
            content = found or "Nothing about that in the company knowledge. Say you don't have that information."
        elif on_function_call and any(f.get("name") == name for f in (functions or link.functions or [])):
            try:
                content = on_function_call(name, args)
            except Exception as e:
                logger.warning(f"Function {name} failed: {e}")
                content = "That could not be recorded. Carry on with the conversation."
            save()
        else:
            content = "Unknown function."
        link.send_json({"type": "FunctionCallResponse", "id": fn.get("id"), "name": name, "content": content})

    def handle(data: dict) -> None:
        kind = data.get("type")
        if kind == "ConversationText":
            text = (data.get("content") or "").strip()
            if not text:
                return
            st["last_activity"] = time.time()
            role = "agent" if data.get("role") == "assistant" else user_role
            if role != "agent":
                text = spoken_numbers.digits(text)
            last = transcript[-1] if transcript else {}
            if role == "agent" and last == {"role": "agent", "text": text}:
                return                  # the greeting, already written down
            # Deepgram sends a turn sentence by sentence: one line per turn.
            if last.get("role") == role and not last.get("interrupted"):
                last["text"] = f"{last['text']} {text}"
            else:
                transcript.append({"role": role, "text": text})
            if role == "agent":
                audit.event("agent_speaks", text=text, engine="deepgram-agent")
                if _HOLD_LINE.search(text):
                    session.transfer_announced = True    # the transfer doesn't say it again
            else:
                heard = transcript[-1]["text"]
                last_user["text"] = heard
                audit.event("heard", text=text, engine="deepgram-agent")
                hit = decide(heard) if decide else None
                if hit:
                    decided(hit[0], heard, {"said": hit[1], "by": "guardrails"})
                elif wants_transfer and not st["transfer"] and wants_transfer(heard):
                    st["want_transfer_at"] = time.time()   # if the LLM doesn't, we put them through
            save()
        elif kind == "UserStartedSpeaking":
            st["last_activity"] = time.time()
            st["idle_prompted"] = False
            if st["protect"]:
                audit.event("talk_during_greeting", note="the greeting keeps playing")
                return
            if not behavior["allow_interrupts"]:
                audit.event("talk_during_reply", note="barge-in is off: the agent keeps talking")
                return
            with link.lock:
                dropped = len(link.out)
                link.out.clear()        # barge-in: stop the agent now
            if dropped and transcript and transcript[-1].get("role") == "agent":
                transcript[-1]["interrupted"] = True
                audit.event("barge_in", dropped_seconds=round(dropped / 8000, 2))
        elif kind == "AgentStartedSpeaking":
            st["agent_started_at"] = time.time()
            st["last_activity"] = time.time()
        elif kind == "AgentAudioDone":
            st["audio_done_at"] = time.time()
            st["last_activity"] = time.time()
            st["greeting_done"] = True
        elif kind == "FunctionCallRequest":
            for fn in data.get("functions") or []:
                if fn.get("client_side", True):
                    on_function(fn)
        elif kind == "Error":
            why = data.get("description") or data.get("message") or str(data)
            audit.event("voice_agent_error", error=why, code=data.get("code"))
            logger.warning(f"Call {session.call_id[:8]}: Deepgram Voice Agent error: {why}")
        elif kind == "Warning":
            audit.event("voice_agent_warning", warning=data.get("description") or str(data))

    if greeting:
        transcript.append({"role": "agent", "text": greeting})
        save()
    link.bind(handle)
    with link.lock:
        ready_audio = len(link.out)
    audit.event("voice_agent_started", llm=f"{s['deepgram'].get('agent_llm_provider')}/"
                                           f"{s['deepgram'].get('agent_llm_model')}",
                voice=s["deepgram"].get("tts_voice"), stt=s["deepgram"].get("stt_model"),
                greeting_ready_seconds=round(ready_audio / 8000, 1),
                connected_seconds_ago=round(time.time() - link.started, 1))
    logger.info(f"Call {session.call_id[:8]}: on the Deepgram Voice Agent")
    session.clock = time.time()          # don't play catch-up with audio from the connect wait
    line_end = time.time()
    # The reply pause: a reply starts only once the caller has been quiet
    # this long (and never waits longer than that once it is ready).
    pause = voice.reply_pause(s)
    caller_voice_at = 0.0
    reply_ready_at = None
    result = "done"
    timed_out = False
    try:
        while session._answered() and not should_stop():
            pcm16 = session._frame_in()
            link.send_audio(pcm16)
            now = time.time()
            if pcm16 and audioop.rms(pcm16, 2) >= CALLER_VOICE_RMS:
                caller_voice_at = now
            with link.lock:
                hold = False
                if link.out and now > line_end and not st["protect"]:
                    # A new reply (the line is quiet): wait for the pause.
                    reply_ready_at = reply_ready_at or now
                    hold = now - caller_voice_at < pause and now - reply_ready_at < pause
                if not link.out:
                    reply_ready_at = None
                while link.out and not hold and line_end < now + PLAY_AHEAD:
                    chunk = bytes(link.out[:800])
                    del link.out[:800]
                    session._write(chunk)
                    line_end = max(line_end, now) + len(chunk) / 8000.0
                pending = len(link.out)
            if st["protect"] and st["greeting_done"] and not pending and now > line_end:
                st["protect"] = False   # the opening has played: the caller may now interrupt
            if link.closed and not pending and now > line_end:
                if st["end_at"] is None:
                    result = "dropped"
                    logger.warning(f"Call {session.call_id[:8]}: the Deepgram Voice Agent connection closed mid-call")
                break
            if st["stop_now"]:
                break                   # voicemail: the session takes over the line
            wanted = st["want_transfer_at"]
            if wanted and not st["transfer"] and st["end_at"] is None and not pending and now > line_end \
                    and st["audio_done_at"] >= st["agent_started_at"] and now - wanted > TRANSFER_BACKUP_WAIT:
                # They asked for a person and the LLM didn't put them through.
                why = transfer("asked for a person")
                link.send_json({"type": "InjectAgentMessage", "message":
                                TRANSFER_LINE if not why else
                                "I'm sorry, none of my colleagues can take the call right now. Would you like one of "
                                "them to call you back, or would you like to leave a message?"})
                st["last_activity"] = now
                continue
            if st["end_at"] is not None:
                # Hang up once the goodbye has played (or it never comes).
                agent_quiet = st["audio_done_at"] >= st["agent_started_at"]
                said_goodbye = st["audio_done_at"] > st["end_at"] or (agent_quiet and now - st["end_at"] > 4)
                if (said_goodbye and not pending and now > line_end + 0.4) or now - st["end_at"] > END_GRACE:
                    break
                continue
            if deadline and now > deadline and not timed_out:
                timed_out = True
                link.send_json({"type": "InjectAgentMessage",
                                "message": "I'm afraid we've reached the time limit for this call. Thank you, goodbye."})
                decided("end_call", "", {"reason": "time limit"})
                continue
            idle = now - st["last_activity"]
            if not pending and now > line_end and idle > idle_prompt and not st["idle_prompted"]:
                st["idle_prompted"] = True
                st["last_activity"] = now
                link.send_json({"type": "InjectAgentMessage", "message": "Are you still there?"})
            elif st["idle_prompted"] and idle > IDLE_END and not pending and now > line_end:
                link.send_json({"type": "InjectAgentMessage",
                                "message": "I can't hear anything, so I'll end the call now. Goodbye."})
                decided("end_call", "", {"reason": "silence"})
    finally:
        link.close()
        save()
    return result

