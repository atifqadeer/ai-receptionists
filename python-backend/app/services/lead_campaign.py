"""
Settings > Agent > Lead Generation: the headhunting call to nurses who
have not applied (Kingsbury's "Recruiter Call Scripts - Amanda"). A job call
whose record has campaign "leads" uses this script instead of the applicant
one (opening, not-interested retry, the nursing-home objection, the qualifying
questions and what happens at the end). Applicant calls are unchanged.

The script, as calls go:
  opening       greeting + "exciting opportunities in nursing homes near you"
  looking       -> the qualifying questions
  not looking   -> one retry ("better pay rate, closer to where you live");
                   yes -> the questions; no -> the polite goodbye (not_interested,
                   or the Do Not Call list when `not_interested_dnc`)
  no nursing    -> ask why (a bad experience or never worked in one);
  homes            bad experience -> the reassurance, then the questions;
                   not at all -> the polite goodbye
  questions     asked one at a time (screening.Screener). A question with
                on_fail "follow_up" (sponsorship) doesn't fail the lead: the
                agent says `fail_line`, the call ends as interested and a
                recruiter follow-up is booked. on_fail "end": the goodbye.
  passed        the transfer line, then the live-agent transfer (Agents Setup)

Placeholders: {name} the contact's first name, {agent} the agent's name,
{company} the company name, {postcode} the postcode from the record.

Several lead campaigns can exist (Settings > Agent > Lead Generation shows
each in its own accordion), each with its own script, questions and an on/off
switch. A leads call carries `lead_campaign_id`; calls of a campaign that is
off stay queued and are not dialled until it is switched on again.

MySQL document "lead_campaign": {"campaigns": [{id, name, enabled, ...}]}.
An older single-script document is read as one campaign.
"""

import re
import threading
import uuid
from typing import Optional

from app.core import store

_DOC = "lead_campaign"
_lock = threading.Lock()
CAMPAIGNS = ("applicants", "leads")


def _q(qid: str, label: str, ask: str, rule: str = "note", need: str = "", on_fail: str = "end",
       fail_line: str = "") -> dict:
    return {"id": qid, "label": label, "ask": ask, "rule": rule, "need": need, "min": 0, "enabled": True,
            "on_fail": on_fail, "fail_line": fail_line}


DEFAULTS = {
    "enabled": True,
    "role": "Nurse",          # the job title used when a lead's record has none
    "opening": ("Hi {name}, this is {agent} from {company}. I hope I'm catching you at a good time! "
                "I've been following your work and wanted to reach out because we have some exciting opportunities in nursing homes near you."),
    "not_interested_retry": ("That's fine, {name}. If you don't mind, I may have something for you with a better pay "
                             "rate, and closer to where you live. Would you like me to tell you a bit more about it?"),
    "not_interested_final": ("No problem at all, {name}. I'll make a note of this in my system, so we won't disturb "
                             "you again. Have a lovely day!"),
    "not_interested_dnc": True,
    "no_nursing_homes_match": ("not interested in nursing home, don't want nursing home, do not want nursing home, "
                               "no nursing homes, not nursing homes, not a nursing home, hospital based, "
                               "hospital role, hospital job, only hospital, prefer hospital, looking for a hospital"),
    "no_nursing_homes_ask": ("If you don't mind me asking, is it due to a previous bad experience or simply because "
                             "you've never worked in a nursing home?"),
    "bad_experience_reply": ("I completely understand. However, not every nursing home is the same, and we work with "
                             "reputable facilities. Would you mind if I shared a little more information about them?"),
    "no_nursing_homes_final": ("No problem at all, {name}. I will try to figure out something else for you. Thank you "
                               "so much for your precious time."),
    "before_questions": "Of course. Just before I share the details,",
    "questions": [
        _q("postcode", "Postcode", "can I quickly confirm: are you still living at this postcode, {postcode}?"),
        _q("nursing-home", "Happy in a nursing home", "Kindly confirm: would you be happy working in a nursing home?",
           "yes", "to be happy working in a nursing home", "end",
           "No problem at all, {name}. I will try to figure out something else for you. Thank you so much for your "
           "precious time."),
        _q("salary", "Minimum salary", "Could you please tell me your minimum salary expectations?"),
        _q("sponsorship", "Needs sponsorship",
           "Do you have the right to work in the UK, or would you need sponsorship?",
           "no", "no visa sponsorship", "follow_up",
           "At the moment, I don't have any vacancy that can offer sponsorship, but I can check with the employer. "
           "If they can offer that, we will get back to you. Thank you for your time, {name}."),
        _q("transport", "Drive or public transport", "One more quick question: do you drive or rely on public transport?"),
    ],
    "transfer_line": ("Brilliant, {name}. Thank you for providing all that information. I'm connecting you to my "
                      "recruitment associate to discuss our live vacancies. Thank you for your time, {name}. Please hold for a moment while I transfer "
                      "your call."),
    "no_transfer_line": ("Brilliant, {name}. Thank you for providing all that information. My recruitment associate "
                         "will call you shortly to discuss our live vacancies."),
}
_TEXTS = ("role", "opening", "not_interested_retry", "not_interested_final", "no_nursing_homes_match",
          "no_nursing_homes_ask", "bad_experience_reply", "no_nursing_homes_final", "before_questions",
          "transfer_line", "no_transfer_line")


DEFAULT_NAME = "Nurses - nursing homes"


def _clean_campaign(data: dict, fallback_id: str = "") -> dict:
    """One campaign with every field, defaults filled in."""
    data = data if isinstance(data, dict) else {}
    out = {k: (str(data.get(k)).strip()[:800] if data.get(k) else DEFAULTS[k]) for k in _TEXTS}
    cid = re.sub(r"[^a-z0-9-]+", "", str(data.get("id") or fallback_id or "").lower())[:24] or uuid.uuid4().hex[:10]
    out = {"id": cid, "name": str(data.get("name") or "").strip()[:80] or DEFAULT_NAME, **out}
    out["enabled"] = bool(data.get("enabled", DEFAULTS["enabled"]))
    out["not_interested_dnc"] = bool(data.get("not_interested_dnc", DEFAULTS["not_interested_dnc"]))
    qs = data.get("questions")
    out["questions"] = [c for c in (_clean_question(q) for q in qs[:20]) if c] if isinstance(qs, list) \
        else [dict(q) for q in DEFAULTS["questions"]]
    return out


def campaigns() -> list:
    """Every lead campaign, in the order shown in Settings."""
    data = store.get_doc(_DOC)
    if not isinstance(data, dict):
        data = {}
    if isinstance(data.get("campaigns"), list):
        out, seen = [], set()
        for c in data["campaigns"]:
            c = _clean_campaign(c)
            if c["id"] in seen:
                c["id"] = uuid.uuid4().hex[:10]
            seen.add(c["id"])
            out.append(c)
        return out
    # The old single script (or nothing saved yet): one campaign.
    return [_clean_campaign({**data, "name": data.get("name") or DEFAULT_NAME}, "default")]


def template() -> dict:
    """A new campaign: the default script, switched off until it is ready."""
    return {**_clean_campaign({}, "new"), "id": "", "name": "", "enabled": False}


def find(key: str) -> Optional[dict]:
    """A campaign by id or (case-insensitive) name."""
    key = str(key or "").strip().lower()
    if not key:
        return None
    return next((c for c in campaigns() if c["id"] == key or c["name"].strip().lower() == key), None)


def get(campaign_id: str = "") -> dict:
    """One campaign: `campaign_id`, else the first one switched on, else the first."""
    all_ = campaigns()
    return (next((c for c in all_ if c["id"] == campaign_id), None) if campaign_id else None) \
        or next((c for c in all_ if c["enabled"]), None) or all_[0]


def is_on(call: dict) -> bool:
    """False for a leads call whose campaign is switched off (it isn't dialled)."""
    if not is_lead(call):
        return True
    c = next((x for x in campaigns() if x["id"] == (call or {}).get("lead_campaign_id")), None)
    return bool(c["enabled"]) if c else any(x["enabled"] for x in campaigns())


def _clean_question(q: dict) -> Optional[dict]:
    ask = str(q.get("ask") or "").strip()[:400]
    if not ask:
        return None
    rule = q.get("rule") if q.get("rule") in ("yes", "no", "min", "note") else "note"
    try:
        minimum = float(q.get("min") or 0)
    except (TypeError, ValueError):
        minimum = 0
    label = str(q.get("label") or ask[:30]).strip()[:60]
    return {"id": str(q.get("id") or re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:20] or "q")[:20],
            "label": label, "ask": ask, "rule": rule, "need": str(q.get("need") or "").strip()[:120],
            "min": minimum, "enabled": bool(q.get("enabled", True)),
            "on_fail": "follow_up" if q.get("on_fail") == "follow_up" else "end",
            "fail_line": str(q.get("fail_line") or "").strip()[:600]}


def save(data: dict) -> dict:
    """Save every campaign: {"campaigns": [...]}. At least one is kept."""
    items = data.get("campaigns") if isinstance(data, dict) else None
    if not isinstance(items, list):
        items = [data]
    cleaned, seen = [], set()
    for c in items[:50]:
        c = _clean_campaign(c)
        if c["id"] in seen:
            c["id"] = uuid.uuid4().hex[:10]
        seen.add(c["id"])
        cleaned.append(c)
    if not cleaned:
        cleaned = [_clean_campaign({}, "default")]
    with _lock:
        store.put_doc(_DOC, {"campaigns": cleaned})
    return listing()


def set_enabled(campaign_id: str, enabled: bool) -> dict:
    """The on/off switch of one campaign, saved straight away."""
    with _lock:
        all_ = campaigns()
        hit = next((c for c in all_ if c["id"] == campaign_id), None)
        if not hit:
            raise KeyError(campaign_id)
        hit["enabled"] = bool(enabled)
        store.put_doc(_DOC, {"campaigns": all_})
    return listing()


def listing() -> dict:
    return {"campaigns": campaigns(), "template": template()}


def is_lead(call: dict) -> bool:
    return (call or {}).get("campaign") == "leads"


def fill(text: str, call: dict, agent: str = "", company: str = "") -> str:
    a = (call or {}).get("applicant") or {}
    postcode = (a.get("postcode") or "").strip()
    out = (text or "").replace("{name}", a.get("first_name") or "there").replace("{agent}", agent or "") \
        .replace("{company}", company or "")
    if "{postcode}" in out and not postcode:
        # No postcode on the record: ask for it instead of confirming it.
        out = re.sub(r"(are you still living at|is) this postcode,?\s*\{postcode\}\??", "what is your postcode?", out)
        out = out.replace("{postcode}", "your postcode")
    return re.sub(r"\s+,", ",", out.replace("{postcode}", postcode)).strip()


def role(call: dict, agent: str = "", company: str = "") -> dict:
    """The questions as a screening role (screening.Screener), filled in for this call."""
    s = get((call or {}).get("lead_campaign_id") or "")
    qs = [{**q, "ask": fill(q["ask"], call, agent, company), "fail_line": fill(q.get("fail_line", ""), call, agent, company)}
          for q in s["questions"] if q.get("enabled", True)]
    return {"id": "leads", "name": "Leads", "enabled": True, "match": "", "questions": qs}


def _norm(text: str) -> str:
    t = (text or "").lower().replace("’", "'")
    t = re.sub(r"\b(dont|doesnt|cant|isnt|im)\b", lambda m: {"dont": "don't", "doesnt": "doesn't", "cant": "can't",
                                                           "isnt": "isn't", "im": "i'm"}[m.group(1)], t)
    return " " + re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", t)) + " "


def no_nursing_homes(text: str, s: Optional[dict] = None) -> bool:
    said = _norm(text)
    return any(f" {p} " in said for p in (_norm(x).strip() for x in (s or get())["no_nursing_homes_match"].split(","))
               if p)


_BAD = re.compile(r"\b(bad|terrible|awful|horrible|poor|negative|not good|didn'?t (like|enjoy)|hated?|stress\w*|"
                  r"understaff\w*|experience)\b")
_NEVER = re.compile(r"\b(never (worked|been|done)|not at all|just (don'?t|not)|don'?t want|no thanks?|"
                    r"not for me|only hospital|prefer hospital)\b")


_NOT_LOOKING = re.compile(r"\b(not looking|(started|starting|got|found|have|got myself) a new (job|role|position)|"
                          r"(just|recently) started|already (have|got) a (job|role)|happy (where i am|in my (current )?(job|role))|"
                          r"not interested( at the moment| right now| for now)?)\b")
_GO = re.compile(r"\b(tell me( more)?|what (do|have) you (have|got)|what is it( about)?|what'?s it about|go (on|ahead)|"
                 r"sure|why not|ok(ay)?|yes|yeah|yep|alright|i'?m listening)\b")


def not_looking(text: str) -> bool:
    """ "I'm not looking", "I've recently started a new job": the not-looking branch."""
    return bool(_NOT_LOOKING.search(_norm(text)))


def wants_to_hear(text: str) -> bool:
    """ "OK, tell me what do you have?", "go on", "yes": carry on to the questions."""
    t = _norm(text)
    return bool(_GO.search(t)) and not re.search(r"\b(no|not|don'?t)\b", t)


def why_not_nursing_homes(text: str) -> Optional[str]:
    """The answer to "a bad experience, or never worked in one?":
    "bad", "never" or None (unclear)."""
    t = _norm(text)
    if _BAD.search(t) and not re.search(r"\bno bad\b|\bnot (a )?bad\b", t):
        return "bad"
    if _NEVER.search(t) or re.fullmatch(r"\s*(no|nope|nah|never)\s*", t):
        return "never"
    return None


def voice_prompt_rules(call: dict, agent: str, company: str, transfer: Optional[bool]) -> str:
    """The script for the Deepgram Voice Agent's LLM on a leads call."""
    s = get((call or {}).get("lead_campaign_id") or "")
    f = lambda t: fill(t, call, agent, company)
    qs = role(call, agent, company)["questions"]
    lines = []
    for q in qs:
        kind = {"yes": "yes/no", "no": "yes/no", "min": "number"}.get(q["rule"], "open")
        extra = ""
        if q["rule"] != "note":
            if q.get("on_fail") == "follow_up":
                extra = (f" If the answer doesn't meet it ({q.get('need')}), record_screening_answer tells you to say: "
                         f"\"{q['fail_line']}\"")
            else:
                extra = f" If the answer is no, record_screening_answer tells you what to say (explain the requirements and answer their questions before ending the call)."
        lines.append(f'  - id {q["id"]} ({kind}): "{q["ask"]}"{extra}')
    end = s["transfer_line"] if transfer else s["no_transfer_line"]
    return f"""
THIS IS A HEADHUNTING CALL (leads campaign): {call.get('applicant', {}).get('first_name') or 'the contact'} has not
applied; follow this script closely, in its wording (adapt slightly only to sound natural).

BRANCHES after the opening:
1. LOOKING / curious ("yes", "what is it about?", "tell me more"): go to the QUESTIONS.
2. NOT LOOKING ("not looking", "not interested at the moment", "I've recently started a new job"): say once:
   "{f(s['not_interested_retry'])}"
   - If yes: go to the QUESTIONS.
   - If still no: say "{f(s['not_interested_final'])}" and call end_call with outcome {"do_not_call" if s['not_interested_dnc'] else "not_interested"}.
   Make the retry only ONCE in the call.
3. DOESN'T WANT NURSING HOMES ("not interested in nursing home work", "looking for a hospital role"): ask
   "{f(s['no_nursing_homes_ask'])}"
   - A bad experience: say "{f(s['bad_experience_reply'])}" If yes: go to the QUESTIONS; if no, the goodbye below.
   - Doesn't want nursing homes at all: say "{f(s['no_nursing_homes_final'])}" and call end_call with outcome not_interested.

QUESTIONS: start with "{s['before_questions']}" when they asked to hear more, then ask these one at a time, in order.
After each answer call record_screening_answer and do exactly what it returns:
{chr(10).join(lines)}

AFTER THE LAST QUESTION (record_screening_answer says passed): say "{f(end)}"{" then call end_call with outcome interested (the call is transferred: don't say goodbye)." if transfer else " Then ask if they have any questions and call end_call with outcome interested."}
Company questions are answered from lookup_company_info; never promise sponsorship, a salary or a job.
"""


class Rebuttal:
    """Step 2 of the script ("Not looking / not interested / just started a
    new job") on one call, for the Deepgram Voice Agent path and the dial
    pad. The first no gets "Ask once more" and the call carries on; a no
    to that (a plain "no" counts) gets "If they still say no" and the call
    ends: on the Do Not Call list when that box is ticked, else
    not_interested. A yes ("tell me more") carries on as usual.

    `script`: a campaign (get()); `fill_fn(text)`: its placeholders filled
    in for this call. Lines: .retry, .final; .outcome for the final no."""

    def __init__(self, script: dict, fill_fn):
        self.retry = fill_fn(script["not_interested_retry"])
        self.final = fill_fn(script["not_interested_final"])
        self.dnc = bool(script["not_interested_dnc"])
        self.match = script
        self.state = None        # None; "asked": waiting for their answer; "done": the retry was made
        self.nursing = False     # the "no nursing homes" branch came up (it has its own goodbye)

    @property
    def outcome(self) -> str:
        return "do_not_call" if self.dnc else "not_interested"

    @property
    def made(self) -> bool:
        return self.state is not None

    def hear(self, text: str, said_no: bool = False) -> Optional[tuple]:
        """One caller sentence. said_no: the caller's no as the call sees it
        (call_intents.detect said not_interested, or a bare "no" to "are you
        looking?"). ("retry", line) on the first no, ("final", line) on a no
        after it, None to carry on."""
        from app.services import call_intents
        replying = self.state == "asked"
        if replying:
            self.state = "done"
        if no_nursing_homes(text, self.match):
            self.nursing = True
            return None          # the nursing-home branch, not this one
        no = said_no or not_looking(text) or (replying and call_intents.is_bare_no(text)) or \
            call_intents.detect(text, allow_voicemail=False) == "not_interested"
        if replying and wants_to_hear(text) and not no:
            return None
        if not no:
            return None
        if self.state is None:
            self.state = "asked"
            return "retry", self.retry
        return "final", self.final

    def hold_end(self, outcome: str, last_heard: str) -> str:
        """The Voice Agent's LLM called end_call: when it is ending on a
        first "not interested" without making the retry, the instruction
        to send back instead (the call goes on); else "" (the call ends)."""
        from app.services import call_intents
        if outcome not in ("not_interested", "do_not_call") or self.made or self.nursing:
            return ""
        if call_intents.detect(last_heard, allow_voicemail=False) == "do_not_call":
            return ""            # they asked not to be called again
        self.state = "asked"
        return (f'Do NOT end the call yet. Say exactly: "{self.retry}" Then wait for their answer. If they still say '
                f'no, say "{self.final}" and call end_call with outcome {self.outcome}.')

    def prompt_rule(self) -> str:
        """The rule for the Voice Agent's LLM (the dial pad's prompt)."""
        return (f"NOT LOOKING / NOT INTERESTED / JUST STARTED A NEW JOB (or a plain no to whether they are looking): "
                f"don't end the call. Say once: \"{self.retry}\" and wait for their answer. If yes, or they want to "
                f"hear more: carry on and tell them about it. If they still say no: say \"{self.final}\" and call "
                f"end_call with outcome {self.outcome}. Make this retry only ONCE in the call.")
