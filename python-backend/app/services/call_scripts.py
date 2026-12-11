"""
Settings > Agent > Scripts > Response scripts, and the one set of rules that
tells the agent which source answers what. Used by every channel (outbound
job calls, inbound and dial-pad calls, the test chat and the website chat),
so the agent picks its answers the same way everywhere:

  company questions      who we are, services, roles, hours, office, contact
                         details, pay, requirements, policies, how to apply
                         -> the KNOWLEDGE (Agent Setup > Knowledge Base:
                            business information, FAQs, company knowledge,
                            knowledge documents)
  decisions, objections  interested, not interested, unsure, and concerns
                         such as pay, distance, shifts, no CV, visa
                         -> these SCRIPTS (the reply written here)
  interested in a role   that has screening questions (Scripts > Screening
                         questions, e.g. Nurse)
                         -> those questions, one at a time; they replace a
                            "Candidate Screening Questions" list in the
                            role's knowledge document

The MySQL document "call_scripts":
  {"interested", "not_interested", "unsure": the replies,
   "objections": [{"id", "label", "match": phrases, comma separated,
                   "reply", "enabled"}]}
"""

import re
import threading
import uuid
from typing import Optional

from app.core import store

_DOC = "call_scripts"
_lock = threading.Lock()


def _o(label: str, match: str, reply: str) -> dict:
    return {"id": re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:20], "label": label, "match": match,
            "reply": reply, "enabled": True}


# Starting wording: kept to what the knowledge already says (pay depends on
# the employer, sponsorship is never promised), for the business to edit.
DEFAULTS = {
    "interested": ("Wonderful, I've noted that you're interested. A recruiter from our team will contact you "
                   "shortly to arrange the next steps."),
    "not_interested": "No problem at all, thank you for letting me know. I've noted that you're not interested.",
    "unsure": ("That's completely fine, there's no pressure at all. Would it help if I told you a bit more, like "
               "the hours, the pay or the location?"),
    "objections": [
        _o("Pay too low", "pay is too low, pay is low, rate is too low, rate is low, not enough money, "
                          "salary is too low, need more money, doesn't pay enough, don't pay enough, pay more",
           "I understand, pay matters. The rate depends on the employer and the vacancy, so our recruiter will "
           "confirm the exact figure with you and can look at better-paid roles too."),
        _o("Too far away", "too far, long way, commute, distance, can't travel, cannot travel, no car, "
                           "don't drive, location doesn't suit, not near me",
           "That's helpful to know. Our recruiter can look for roles closer to you. Which area would suit you best?"),
        _o("Shifts or hours", "night shifts, nights, weekends, the hours, shift pattern, shifts don't suit, "
                              "only days, only part time, childcare",
           "Thanks for telling me. Shift patterns vary by vacancy, and our recruiter can match you with roles that "
           "fit your availability. What hours would work best for you?"),
        _o("No CV", "no cv, don't have a cv, cv isn't ready, cv is not ready, cv not ready, need to update my cv, "
                    "cv is out of date",
           "That's no problem. You can send your CV later, and our recruiter can help you get it ready. "
           "Shall I note your interest in the meantime?"),
        _o("Visa or sponsorship", "visa, sponsorship, sponsor, work permit",
           "Sponsorship depends on the specific vacancy, so I can't promise it, but our recruiter can check "
           "that for you."),
        _o("Not experienced enough", "not experienced enough, not enough experience, not qualified, "
                                     "don't have the experience, newly qualified, just qualified",
           "Requirements vary from role to role, and our recruiter can check which roles fit your experience. "
           "Would you like me to pass your details on?"),
    ],
}


def _clean_objection(o: dict) -> Optional[dict]:
    label = str(o.get("label") or "").strip()[:80]
    reply = str(o.get("reply") or "").strip()[:600]
    if not label or not reply:
        return None
    return {"id": str(o.get("id") or uuid.uuid4().hex[:8])[:20], "label": label,
            "match": str(o.get("match") or "").strip()[:400], "reply": reply, "enabled": bool(o.get("enabled", True))}


def get() -> dict:
    data = store.get_doc(_DOC)
    if not isinstance(data, dict):
        return {**DEFAULTS, "objections": [dict(o) for o in DEFAULTS["objections"]]}
    out = {k: str(data.get(k) or DEFAULTS[k]).strip() for k in ("interested", "not_interested", "unsure")}
    objections = data.get("objections")
    out["objections"] = [c for c in (_clean_objection(o) for o in objections or []) if c] \
        if isinstance(objections, list) else [dict(o) for o in DEFAULTS["objections"]]
    return out


def save(data: dict) -> dict:
    value = {k: (str(data.get(k) or "").strip()[:600] or DEFAULTS[k]) for k in ("interested", "not_interested", "unsure")}
    value["objections"] = [c for c in (_clean_objection(o) for o in (data.get("objections") or [])[:40]) if c]
    with _lock:
        store.put_doc(_DOC, value)
    return value


def _norm(text: str) -> str:
    t = (text or "").lower().replace("’", "'")
    t = re.sub(r"\b(dont|doesnt|cant|isnt|im)\b", lambda m: {"dont": "don't", "doesnt": "doesn't", "cant": "can't",
                                                           "isnt": "isn't", "im": "i'm"}[m.group(1)], t)
    return " " + re.sub(r"[^a-z0-9' ]+", " ", t) + " "


def objection_for(text: str, scripts: Optional[dict] = None) -> Optional[dict]:
    """The objection script whose phrases the person said, else None.
    Only for statements: "what's the pay?" is a company question."""
    said = re.sub(r"\s+", " ", _norm(text))
    best, best_len = None, 0
    for o in (scripts or get())["objections"]:
        if not o.get("enabled", True):
            continue
        for p in (x.strip() for x in o["match"].split(",")):
            p = re.sub(r"\s+", " ", _norm(p)).strip()
            if p and f" {p} " in said and len(p) > best_len:
                best, best_len = o, len(p)
    return best


# ---- the instructions for the AI model ----

def _screening_block(roles: list) -> str:
    out = []
    for r in roles:
        lines = []
        for i, q in enumerate(r["questions"], 1):
            must = {"yes": f" [MUST: yes - needs {q.get('need') or 'a yes'}]",
                    "no": f" [MUST: no - needs {q.get('need') or 'a no'}]",
                    "min": f" [MUST: at least {q.get('min'):g} - needs {q.get('need') or 'the minimum'}]"}.get(q["rule"], "")
            lines.append(f"  {i}. \"{q['ask']}\"{must}")
        out.append(f"{r['name']} (when they want a role matching: {r.get('match') or r['name']}):\n" + "\n".join(lines))
    return "\n".join(out)


def screening_roles() -> list:
    """The enabled screening roles with their enabled questions."""
    from app.services import screening
    s = screening.get()
    if not s.get("enabled", True):
        return []
    roles = []
    for r in s.get("roles") or []:
        qs = [q for q in r.get("questions") or [] if q.get("enabled", True)]
        if r.get("enabled", True) and qs:
            roles.append({**r, "questions": qs})
    return roles


def routing_rules(who: str = "caller", screening_inline: bool = True, lookup: bool = False,
                  interested_rule: str = "", not_interested_rule: str = "") -> str:
    """Which source answers what, with the scripts themselves.
    who: "caller", "applicant" or "visitor". screening_inline: list the
    screening questions here (inbound calls and chats); outbound job calls
    have their own screening steps with record_screening_answer.
    lookup: the agent has lookup_company_info (voice calls).
    interested_rule / not_interested_rule: the channel's own steps for those
    (transfer, referral offer...), said after the script reply."""
    s = get()
    objections = [o for o in s["objections"] if o.get("enabled", True)]
    obj_lines = "\n".join(f"  - {o['label']} (e.g. {o['match']}): \"{o['reply']}\"" for o in objections) or "  (none)"
    where = "the KNOWLEDGE section" + (" (call lookup_company_info for anything not in it)" if lookup else "")
    text = f"""
=== WHERE EACH ANSWER COMES FROM (follow strictly) ===
A. QUESTIONS ABOUT THE COMPANY OR A ROLE (who we are, services, roles we recruit for, hours, office, contact details,
   pay, requirements, policies, how to apply): answer ONLY from {where}. Never answer them from the scripts.
B. THE {who.upper()}'S DECISION OR AN OBJECTION (interested, not interested, unsure, or a concern / rebuttal such as
   pay, distance, shifts, no CV, visa): reply with the matching CALL SCRIPT below. You may adapt the wording slightly
   but keep its meaning; never invent your own rebuttal or promise. One rebuttal per concern: if they still say no,
   accept it politely. A concern no script covers: acknowledge it briefly and say a recruiter will follow it up.
C. INTERESTED IN A ROLE THAT HAS SCREENING QUESTIONS: give the interested script reply, then ask that role's
   SCREENING QUESTIONS one at a time, in order, waiting for each answer (skip one only if they already answered it).
   These scripted questions replace any "Candidate Screening Questions" list in the knowledge documents. A role
   without scripted questions: ask its knowledge document's screening questions the same way, one at a time.

CALL SCRIPTS (Settings > Agent > Scripts):
- Interested: "{s['interested']}"{(" " + interested_rule.strip()) if interested_rule.strip() else ""}
- Not interested: "{s['not_interested']}"{(" " + not_interested_rule.strip()) if not_interested_rule.strip() else ""}
- Unsure: "{s['unsure']}"
- Objections:
{obj_lines}
"""
    if screening_inline:
        roles = screening_roles()
        if roles:
            text += ("\nSCREENING QUESTIONS (Settings > Agent > Scripts), by role:\n" + _screening_block(roles) +
                     f"\nA [MUST] answer that doesn't meet the need: thank them and say kindly what the role needs; "
                     f"never argue. After the last question: thank them and say a recruiter will be in touch with "
                     f"the next steps.\n")
    return text
