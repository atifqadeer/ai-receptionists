"""
Natural fillers in the agent's speech ("um", "well", "let me see"), so it
sounds like a person and not like it reads a script.

Settings > Voice > Pace > Natural fillers:
  off      the agent says its lines as written
  light    now and then (about one reply in four)   [default]
  natural  more often (about one reply in two)

Only the spoken audio changes: the transcript, the notes and the audit keep
the agent's words as written. Fillers are never added to:
  - the opening / greetings, goodbyes and very short lines
  - lines that already start with a natural opener ("Wonderful!", "Sorry", "Of course")
  - two replies in a row with the same filler
and never inside numbers, phone numbers, names or addresses: a filler only
goes at the start of the reply or just before a detail ("The pay is, um,
twenty two pounds an hour").
"""

import random
import re
from typing import Optional

LEVELS = ("off", "light", "natural")
DEFAULT = "light"
_CHANCE = {"off": 0.0, "light": 0.25, "natural": 0.5}

# Openers by what the reply does.
_ANSWER = ["So,", "Right,", "Well,", "Um,", "Okay, so", "Let me see,", "Sure,"]      # answering a question
_THINK = ["Hmm,", "Let me think,", "Um,", "Well,"]                                   # "I'm not sure" / recruiter will tell you
_ASK = ["So,", "And, um,", "Okay, and", "Right, and"]                                 # asking the next question
_MID = ["um,", "uh,"]                                                                 # just before a detail

# Already a natural start: leave it alone.
_HAS_OPENER = re.compile(
    r"^\s*(um|uh|hmm|so|well|right|okay|ok|oh|ah|sure|yes|yeah|no|great|wonderful|lovely|perfect|brilliant|"
    r"thank|thanks|sorry|of course|absolutely|certainly|hi|hello|hey|good (morning|afternoon|evening)|"
    r"let me|that's a good|i'm sorry|i understand|no problem|not at all)\b", re.I)
_GOODBYE = re.compile(r"\b(good ?bye|bye now|take care)\b", re.I)
_THINKING = re.compile(r"\b(not sure|i don't know|our recruiter (will|can)|good question|i'll (ask|check))\b", re.I)
# "is twenty two pounds", "are nine to five", "is in Leeds": a detail after "is/are".
_DETAIL = re.compile(r"\b(is|are|would be|will be|starts? at|pays?)\s+(?=(about |around |roughly |up to )?"
                     r"(£|\$|€|\d|one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|forty|fifty))", re.I)


def level(s: Optional[dict] = None) -> str:
    from app.services import voice
    s = s or voice.get_settings()
    v = str(s.get("fillers") or DEFAULT).lower()
    return v if v in LEVELS else DEFAULT


class Filler:
    """One per call: remembers the last filler so the agent doesn't repeat itself."""

    def __init__(self, how: Optional[str] = None, rng: Optional[random.Random] = None):
        self.how = how if how in LEVELS else level()
        self.rng = rng or random.Random()
        self.said = 0            # lines spoken on this call
        self.last = ""
        self.last_used = -9      # the line the last filler went on

    def __call__(self, text: str) -> str:
        """`text` as the agent says it, perhaps with a filler."""
        self.said += 1
        chance = _CHANCE.get(self.how, 0.0)
        t = (text or "").strip()
        words = len(t.split())
        if (not chance or self.said == 1 or words < 6 or _GOODBYE.search(t) and words < 25
                or self.said - self.last_used < 2 or self.rng.random() >= chance):
            return text
        # A detail mid-sentence ("The pay is, um, twenty two pounds"), sometimes.
        m = _DETAIL.search(t)
        if m and self.rng.random() < 0.4:
            f = self._pick(_MID)
            return t[:m.end()].rstrip() + ", " + f + " " + t[m.end():]
        if _HAS_OPENER.match(t):
            return text
        pool = _THINK if _THINKING.search(t) else _ASK if t.endswith("?") and words < 18 else _ANSWER
        if not re.match(r"(the|it|that|this|there|we|you|your|our)\b", t, re.I):
            pool = [p for p in pool if not p.startswith("Let me")]      # "Let me see, call me on..." sounds odd
        f = self._pick(pool)
        # "Right, and" + "And are you...": don't say the word twice.
        last = f.rstrip(",").split()[-1].lower()
        t = re.sub(rf"^{re.escape(last)}\b[,\s]*", "", t, flags=re.I) or t
        return f"{f} {t}"        # only heard, so the capital letter doesn't matter

    def _pick(self, pool: list) -> str:
        choices = [p for p in pool if p != self.last] or pool
        self.last = self.rng.choice(choices)
        self.last_used = self.said
        return self.last


VOICE_AGENT_RULE = {
    "light": ("- Sound like a real person, not a script: now and then (about one reply in four) start with a natural "
              "filler such as \"Um,\", \"So,\", \"Well,\", \"Right,\" or \"Let me see,\", or say \"um\" just before a "
              "detail. Never in the opening or a goodbye, never two replies in a row, never inside numbers, names, "
              "addresses or phone numbers."),
    "natural": ("- Sound like a real person, not a script: often (about one reply in two) use a natural filler such as "
                "\"Um,\", \"So,\", \"Well,\", \"Right,\", \"Hmm, let me think,\" or \"you know\", at the start of the "
                "reply or just before a detail. Vary them; never in the opening or a goodbye, never inside numbers, "
                "names, addresses or phone numbers."),
}
