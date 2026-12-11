"""
Screening on job calls (Settings > Agent > Scripts > Screening questions).

Each role (Nurse, Chef, Solicitor...) can have a list of screening questions
that the agent asks once the applicant says they are interested, one at a
time, in the friendly wording given. A question is either
  must-pass   the answer decides whether the applicant goes through to a live
              recruiter: rule "yes" (they must say yes, e.g. an active NMC
              PIN), "no" (they must say no) or "min" (a number of at least
              `min`, e.g. years of experience)
  noted       rule "note": asked and written down for the recruiter (rate,
              shifts, notice period...)

Passed every must-pass question: the applicant is put through to a live
agent (Agents Setup's extensions; a callback when none is free). Failed one:
the agent thanks them, explains what the role needs (every must-pass
requirement), answers their questions about it and only then says goodbye;
the outcome is "not_qualified". A must-pass answer still unclear after asking again:
"review": no transfer, a recruiter calls them back (Follow-ups page).

The setup is the MySQL document "screening". On a call the progress and the
answers are kept in call["state"]["screening"]:
  {"role", "step", "retry", "answers": [{"id", "label", "question", "answer",
   "value", "rule", "result": pass | fail | review | noted}], "verdict"}
verdict: None (still asking), "passed", "failed" or "review".
"""

import re
import threading
import uuid
from typing import Optional

from loguru import logger

from app.core import store

_DOC = "screening"
_lock = threading.Lock()
RULES = ("yes", "no", "min", "note")


def _q(label: str, ask: str, rule: str = "note", need: str = "", minimum: float = 0, enabled: bool = True) -> dict:
    # A fixed id from the label, so the defaults keep their ids until saved.
    return {"id": re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:20], "label": label, "ask": ask, "rule": rule, "need": need,
            "min": minimum, "enabled": enabled}


def _default_roles() -> list:
    # From Kingsbury Personnel's nurse recruitment script. The DBS convictions
    # question is left to the human recruiter.
    return [{
        "id": "nurse", "name": "Nurse", "enabled": True, "match": "nurse, nursing, rgn, rmn",
        "questions": [
            _q("NMC PIN", "How's everything going with your NMC PIN? Is it all active and up to date?",
               "yes", "an active NMC PIN"),
            _q("Right to work in the UK", "And are you all set with your right to work in the UK?",
               "yes", "the right to work in the UK"),
            _q("Years as a nurse", "How long have you been in nursing?", "min", "at least a year of nursing experience", 1),
            _q("Expected hourly rate", "What kind of hourly rate are you aiming for?"),
            _q("Shift pattern", "What does your ideal working week look like? Are you more of a day or a night shift person?"),
            _q("Notice period", "If you were to make a move, how soon would you be able to start?"),
            _q("Weekends", "How do you feel about weekend shifts?"),
            _q("Nursing home experience", "Have you spent much time working in nursing homes?", enabled=False),
            _q("Holidays booked", "Have you got any holidays or breaks coming up that we should keep in mind?", enabled=False),
            _q("Reason for change", "Is there anything specific that's making you think about a new role?", enabled=False),
            _q("Getting to work", "How do you usually get to work?", enabled=False),
            _q("Manager's rota", "Are you happy working to the manager's rota, or do you prefer a set schedule?", enabled=False),
            _q("DBS Update Service", "Are you on the DBS Update Service, or would you need a new DBS?", enabled=False),
        ],
    }]


def get() -> dict:
    """The setup, with the Nurse role pre-filled the first time."""
    try:
        doc = store.get_doc(_DOC)
    except Exception as e:
        logger.warning(f"Screening setup unavailable ({e})")
        doc = None
    if doc is None:
        return {"enabled": True, "roles": _default_roles()}
    return {"enabled": bool(doc.get("enabled", True)), "roles": doc.get("roles") or []}


def _clean_question(q: dict) -> Optional[dict]:
    ask = str(q.get("ask") or "").strip()[:400]
    if not ask:
        return None
    rule = q.get("rule") if q.get("rule") in RULES else "note"
    try:
        minimum = max(0.0, min(100.0, float(q.get("min") or 0)))
    except (TypeError, ValueError):
        minimum = 0.0
    return {"id": str(q.get("id") or uuid.uuid4().hex[:8])[:20], "label": str(q.get("label") or ask[:40]).strip()[:80],
            "ask": ask, "rule": rule, "need": str(q.get("need") or "").strip()[:120], "min": minimum,
            "enabled": bool(q.get("enabled", True))}


def save(data: dict) -> dict:
    roles = []
    for r in data.get("roles") or []:
        name = str(r.get("name") or "").strip()[:80]
        if not name:
            continue
        questions = [c for c in (_clean_question(q) for q in (r.get("questions") or [])[:30]) if c]
        roles.append({"id": str(r.get("id") or uuid.uuid4().hex[:8])[:20], "name": name,
                      "enabled": bool(r.get("enabled", True)),
                      "match": str(r.get("match") or name).strip()[:200], "questions": questions})
    value = {"enabled": bool(data.get("enabled", True)), "roles": roles}
    with _lock:
        store.put_doc(_DOC, value)
    return value


def _keywords(role: dict) -> list:
    return [k.strip().lower() for k in re.split(r"[,;\n]", role.get("match") or role.get("name") or "") if k.strip()]


def role_for(job: dict) -> Optional[dict]:
    """The screening role for a job (its title matches one of the role's
    words), with only its enabled questions; None: no screening."""
    s = get()
    if not s["enabled"]:
        return None
    title = " " + re.sub(r"[^a-z0-9]+", " ", str(job.get("job_title") or job.get("title") or "").lower()) + " "
    for role in s["roles"]:
        if not role.get("enabled", True):
            continue
        if any(f" {re.sub(r'[^a-z0-9]+', ' ', k).strip()} " in title for k in _keywords(role)):
            questions = [q for q in role.get("questions") or [] if q.get("enabled", True)]
            if questions:
                return {**role, "questions": questions}
    return None


# ---- reading an answer ----

_YES = re.compile(r"\b(yes|yeah|yep|yup|ya|sure|certainly|definitely|absolutely|of course|correct|right|i do|i have|"
                  r"i am|i'm (all )?(set|fine|good|sorted)|all (set|good|sorted|fine|in order|up to date)|"
                  r"(it'?s|it is|that'?s|everything'?s|everything is) (all )?(fine|valid|active|good|sorted|in date|"
                  r"up to date|in order|clear|ok(ay)?)|valid|active|up to date|in date|no (problem|problems|issues?)|"
                  r"fully|i can|i will|happy to|fine|ok(ay)?)\b")
_NO = re.compile(r"\b(no|nope|nah|not|never|don'?t|doesn'?t|haven'?t|hasn'?t|isn'?t|aren'?t|can'?t|won'?t|"
                 r"expired|lapsed|suspended|need (a )?visa|none|nothing)\b")
_NO_BUT_YES = re.compile(r"\bno (problem|problems|issues?|worries)\b|\bnot (a )?problem\b")

_WORD_NUMBERS = {"one": 1, "two": 2, "couple": 2, "three": 3, "few": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                 "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20,
                 "thirty": 30, "decade": 10}


def yes_no(text: str) -> str:
    """"yes", "no" or "unclear" for an answer to a yes/no question."""
    from app.services.call_intents import normalize
    t = normalize(text)
    t2 = _NO_BUT_YES.sub(" ", t)
    yes, no = bool(_YES.search(t)), bool(_NO.search(t2))
    if yes and not no:
        return "yes"
    if no and not yes:
        return "no"
    if yes and no:
        # "no, it's all up to date" / "yes, no convictions": the first word decides
        first = re.match(r"\W*(\w+)", t2)
        if first and first.group(1) in ("yes", "yeah", "yep", "yup", "sure", "absolutely", "definitely"):
            return "yes"
        if first and first.group(1) in ("no", "nope", "nah"):
            return "no"
    return "unclear"


def number(text: str) -> Optional[float]:
    """The number in an answer, in years when it says months ("six months" -> 0.5)."""
    from app.services import spoken_numbers
    from app.services.call_intents import normalize
    t = normalize(text)
    t = spoken_numbers.digits(t) or t
    if re.search(r"\bhalf (a|an) year\b", t):
        return 0.5
    m = re.search(r"(\d+(?:\.\d+)?)", t)
    if m:
        n = float(m.group(1))
    else:
        found = [v for k, v in _WORD_NUMBERS.items() if re.search(rf"\b{k}\b", t)]
        if not found and re.search(r"\b(a|an|one) (year|month|week)\b", t):
            found = [1]
        if not found:
            return None
        n = float(max(found))
    if re.search(r"\band a half\b", t):
        n += 0.5
    if re.search(r"\bmonths?\b", t) and not re.search(r"\byears?\b", t):
        n = round(n / 12, 2)
    elif re.search(r"\bweeks?\b", t) and not re.search(r"\byears?\b", t):
        n = round(n / 52, 2)
    return n


def judge(q: dict, answer: str, value: str = "") -> tuple:
    """(value, result) for an answer: result pass | fail | noted | unclear.
    `value` given (by the Voice Agent's LLM) is used instead of reading
    `answer`: yes / no / a number / unclear."""
    rule = q.get("rule") or "note"
    if rule == "note":
        return (answer or value or "").strip(), "noted"
    if rule in ("yes", "no"):
        v = (value or "").strip().lower()
        v = v if v in ("yes", "no", "unclear") else yes_no(answer)
        if v == "unclear":
            return v, "unclear"
        return v, "pass" if v == rule else "fail"
    # min
    n = None
    try:
        n = float(value) if str(value).strip() not in ("", "unclear") else None
    except (TypeError, ValueError):
        n = number(str(value))
    if n is None:
        n = number(answer)
    if n is None:
        return "unclear", "unclear"
    return (int(n) if n == int(n) else n), "pass" if n >= float(q.get("min") or 0) else "fail"


# ---- one call's screening ----

class Screener:
    """The screening on one call; its progress lives in `state` (the
    call's state["screening"]) so it survives between turns."""

    def __init__(self, state: dict, role: dict):
        self.role = role
        self.questions = role["questions"]
        self.st = state.setdefault("screening", {"role": role["name"], "step": 0, "retry": 0, "answers": [],
                                                  "verdict": None, "started": False})

    @property
    def started(self) -> bool:
        return bool(self.st.get("started"))

    @property
    def verdict(self) -> Optional[str]:
        return self.st.get("verdict")

    def current(self) -> Optional[dict]:
        i = self.st["step"]
        return self.questions[i] if i < len(self.questions) else None

    def start(self) -> str:
        """The first question (the applicant has just said they're interested)."""
        self.st["started"] = True
        q = self.current()
        return (q.get("first_ask") or q["ask"]) if q else ""

    def _finish(self) -> str:
        answers = self.st["answers"]
        if any(a["result"] == "fail" for a in answers):
            self.st["verdict"] = "failed"
        elif any(a["result"] == "review" for a in answers):
            self.st["verdict"] = "review"
        else:
            self.st["verdict"] = "passed"
        return self.st["verdict"]

    def failed_line(self) -> str:
        """The question's own goodbye when it was failed (leads campaign), else ""."""
        for a in self.st["answers"]:
            if a["result"] == "fail":
                q = next((q for q in self.questions if q["id"] == a["id"]), {})
                return q.get("fail_line") or ""
        return ""

    def failed_need(self) -> str:
        """What the role needs, for the question they failed."""
        for a in self.st["answers"]:
            if a["result"] == "fail":
                q = next((q for q in self.questions if q["id"] == a["id"]), {})
                return q.get("need") or a["label"].lower()
        return ""

    def requirements(self) -> list:
        """What the role needs: every must-pass question's requirement."""
        return [q.get("need") or q["label"].lower() for q in self.questions
                if q.get("rule") in ("yes", "no", "min") and q.get("on_fail") != "follow_up"]

    def record(self, answer: str, value: str = "", qid: str = "") -> dict:
        """Record the answer to the current question (or `qid`). Returns
        {"result", "next": the next question or None, "verdict", "again":
        ask the same question again}."""
        q = self.current()
        if qid and (not q or q["id"] != qid):
            match = next((i for i, x in enumerate(self.questions) if x["id"] == qid), None)
            if match is not None and match >= self.st["step"]:
                self.st["step"], q = match, self.questions[match]
        if q is None:
            return {"result": None, "next": None, "verdict": self.verdict or self._finish(), "again": False}
        value_out, result = judge(q, answer, value)
        if result == "unclear" and self.st.get("retry", 0) < 1:
            self.st["retry"] = 1
            return {"result": "unclear", "next": q, "verdict": None, "again": True}
        if result == "unclear":
            result = "review"
        self.st["answers"].append({"id": q["id"], "label": q["label"], "question": q["ask"], "answer": answer,
                                   "value": value_out, "rule": q["rule"], "result": result})
        self.st["step"] += 1
        self.st["retry"] = 0
        if result == "fail" and q.get("on_fail") == "follow_up":
            # Leads campaign (sponsorship): not a fail; a recruiter follows it up.
            self.st["answers"][-1]["result"] = "follow_up"
            self.st["verdict"] = "follow_up"
            self.st["follow_up_line"] = q.get("fail_line") or ""
            return {"result": "follow_up", "next": None, "verdict": "follow_up", "again": False}
        if result == "fail":                 # no point asking the rest
            return {"result": result, "next": None, "verdict": self._finish(), "again": False}
        nxt = self.current()
        return {"result": result, "next": nxt, "verdict": None if nxt else self._finish(), "again": False}


def again_line(q: dict) -> str:
    if q.get("rule") in ("yes", "no"):
        return f"Sorry, I didn't quite catch that. {q['ask']} Just a yes or a no is fine."
    if q.get("rule") == "min":
        return f"Sorry, I didn't quite catch that. {q['ask']} Roughly how many years?"
    return f"Sorry, could you say that again? {q['ask']}"


def failed_line(need: str, name: str = "") -> str:
    need = need or "a few things you don't have just yet"
    return (f"Thank you for being so open with me. For this role we do need {need}, so I can't put you forward for "
            f"it today. I'll note your details, and a recruiter will be in touch if something suitable comes up. "
            f"Thank you for your time{', ' + name if name else ''}. Goodbye.")


def _join(items: list) -> str:
    items = [i for i in dict.fromkeys(items) if i]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""


def requirements_line(needs: list) -> str:
    """'For this role we need an active NMC PIN, the right to work in the UK and ...'"""
    return f"For this role we need {_join(needs)}." if needs else ""


_BYE = re.compile(r"\s*(thank you for your time[^.?!]*[.?!]\s*)?(good ?bye|bye)[^.?!]*[.?!]?\s*$", re.I)


def failed_info_line(need: str, needs: list, lead_line: str = "") -> str:
    """Not qualified: don't hang up. Say why, give the full requirements and
    ask if they have questions about them."""
    need = need or "a few things you don't have just yet"
    opening = _BYE.sub("", lead_line).strip() if lead_line else ""
    opening = opening or (f"Thank you for being so open with me. For this role we do need {need}, so I can't put "
                          f"you forward for it just yet.")
    others = [n for n in needs if n != need]
    full = f" Just so you have the full picture, the role needs {_join(needs)}." if others else ""
    return (f"{opening}{full} Once you have {need}, you're very welcome to get back in touch with us, and I'll keep "
            f"your details on file in case something suitable comes up. Do you have any questions about the "
            f"requirements?")


def failed_goodbye(need: str, name: str = "") -> str:
    tail = f" and do get back in touch once you have {need}" if need else ""
    return f"Thank you for your time{', ' + name if name else ''}. Best of luck{tail}. Goodbye."


REVIEW_LINE = ("Thank you, that's everything I need. One of our recruiters will call you shortly to go through a "
               "couple of the details with you.")


def summary_lines(state: dict) -> list:
    """The answers as text lines, for the notes, the CRM and the recruiter."""
    sc = (state or {}).get("screening") or {}
    out = []
    for a in sc.get("answers") or []:
        mark = {"pass": "passed", "fail": "FAILED", "review": "unclear", "noted": "",
                "follow_up": "recruiter to check"}.get(a["result"], "")
        val = a.get("value")
        shown = a.get("answer") if a["rule"] == "note" else f"{val} ({a.get('answer')})" if a.get("answer") else val
        out.append(f"{a['label']}: {shown}" + (f" [{mark}]" if mark else ""))
    if sc.get("verdict"):
        out.append(f"Screening result: {sc['verdict']}")
    return out


# ---- the Deepgram Voice Agent ----

FUNCTION = {
    "name": "record_screening_answer",
    "description": "Record the applicant's answer to one screening question. Call it after EVERY screening answer. "
                   "It returns what to do next: the next question to ask, or how to end.",
    "parameters": {"type": "object", "properties": {
        "question_id": {"type": "string", "description": "the id of the question you asked"},
        "answer": {"type": "string", "description": "the applicant's answer, in their words"},
        "value": {"type": "string", "description": "for yes/no questions: yes, no or unclear; for number questions: "
                                                   "the number of years as digits (months as a fraction, e.g. 0.5), "
                                                   "or unclear; otherwise a short summary of the answer"}},
        "required": ["question_id", "answer", "value"]}}


def voice_rules(role: dict, transfer: Optional[bool]) -> str:
    """The Voice Agent's instructions for the interested applicant: screen first."""
    lines = []
    for q in role["questions"]:
        kind = {"yes": "yes/no", "no": "yes/no", "min": "number of years"}.get(q["rule"], "open")
        lines.append(f'  - id {q["id"]} ({kind}): "{q["ask"]}"')
    after = ("put through to a colleague" if transfer else "passed to a recruiter")
    return ("- Interested: say something like \"Great! I just need to check a few quick things first\", then ask the "
            "SCREENING QUESTIONS below one at a time, in this order, in a warm, natural way (you may adapt the "
            "wording slightly). After each answer call record_screening_answer and do exactly what it returns "
            f"(the next question, or how to end the call). Only a passed screening is {after}. If they ask something "
            "about the job in between, answer briefly, then carry on with the question.\n"
            "SCREENING QUESTIONS:\n" + "\n".join(lines))
