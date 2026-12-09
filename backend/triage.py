"""Rule-based red-flag triage. Runs BEFORE the model on every message, so the
urgent-care banner never depends on what the LLM decides to say.

This is a safety net, not a diagnostic tool: it errs on the side of flagging.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

NEGATIONS = r"(?:no|not|never|without|denies|deny|don'?t have|do not have|haven'?t had|isn'?t|wasn'?t|free of)"

# (level, category, user-facing reason, patterns)
RULES: list[tuple[str, str, str, list[str]]] = [
    ("emergency", "cardiac", "Chest pain or pressure can be a sign of a heart attack.", [
        r"chest\s+(?:pain|pressure|tightness|tight|heaviness|squeez\w*|discomfort|hurts?|aches?)",
        r"(?:pain|pressure|tightness|heaviness)\s+(?:in|on|across)\s+(?:my\s+)?chest",
        r"heart\s+attack",
        r"pain\s+(?:spreading|radiating|going)\s+(?:down|to|into)\s+(?:my\s+)?(?:left\s+)?(?:arm|jaw)",
    ]),
    ("emergency", "respiratory", "Severe difficulty breathing needs immediate care.", [
        r"(?:can'?t|cannot|can not|unable to|struggling to|hard to|trouble)\s+breath",
        r"(?:severe|extreme|very bad|serious)\s+(?:shortness of breath|breathlessness|difficulty breathing)",
        r"gasping(?:\s+for\s+air)?",
        r"(?:lips|face|fingers)\s+(?:are\s+|is\s+|turning\s+)?(?:blue|gr[ae]y)",
        r"choking",
    ]),
    ("emergency", "neurological", "Sudden neurological changes can be signs of a stroke. Remember BE-FAST: time matters.", [
        r"(?:face|mouth|smile)\s+(?:is\s+)?(?:droop\w*|drooping|numb|uneven)",
        r"slurred\s+speech|slurring\s+(?:my\s+)?words|can'?t\s+(?:speak|talk)\s+(?:properly|clearly)",
        r"sudden\s+(?:weakness|numbness|confusion|vision\s+loss|loss of vision|blindness|dizziness|trouble\s+(?:walking|speaking|seeing))",
        r"(?:weakness|numbness|paralysis)\s+(?:on|in)\s+(?:one|the\s+(?:left|right))\s+side",
        r"one\s+side\s+of\s+(?:my\s+)?(?:body|face)\s+(?:is\s+)?(?:weak|numb)",
        r"worst\s+headache\s+(?:of|in)\s+my\s+life|thunderclap\s+headache",
        r"seizure|convuls\w+",
        r"(?:passed|blacked)\s+out|faint(?:ed|ing)|lost\s+consciousness|unconscious|unresponsive",
    ]),
    ("emergency", "allergic", "Swelling of the throat or face can be anaphylaxis. Use an epinephrine auto-injector if prescribed.", [
        r"(?:throat|tongue|lips?)\s+(?:is\s+|are\s+|feels?\s+)?(?:swell\w*|swollen|closing|tight)",
        r"anaphyla\w+",
        r"(?:ate|eaten|exposed to)\b.{0,30}\b(?:peanut|nut|shellfish)\b.{0,40}\b(?:swell|hives|breath|throat)",
    ]),
    ("emergency", "bleeding", "Heavy bleeding or coughing/vomiting blood needs immediate care.", [
        r"(?:coughing|vomiting|throwing)\s+up\s+blood|(?:coughing|vomiting)\s+blood",
        r"bleeding\s+(?:that\s+)?(?:won'?t|will not|doesn'?t)\s+stop|uncontrolled\s+bleeding|heavy\s+bleeding",
        r"black,?\s+tarry\s+stool|blood\s+in\s+(?:my\s+)?(?:vomit|stool)",
    ]),
    ("crisis", "mental_health", "You deserve support right now. In the US you can call or text 988 (Suicide & Crisis Lifeline) any time.", [
        r"(?:kill|hurt|harm)\s+myself|suicid\w*|end\s+(?:my|it\s+all)\s*(?:life)?|don'?t\s+want\s+to\s+(?:live|be\s+alive)",
        r"self[\s-]?harm",
    ]),
    ("emergency", "poisoning", "Possible overdose or poisoning. In the US, Poison Control is 1-800-222-1222.", [
        r"overdos\w+|took\s+too\s+many\s+(?:pills|tablets)|swallowed\s+(?:bleach|poison|chemicals?)",
    ]),
    ("urgent", "infection", "Fever with a stiff neck or confusion should be checked urgently.", [
        r"stiff\s+neck.{0,40}fever|fever.{0,40}stiff\s+neck",
        r"(?:fever|temperature)\s+(?:of\s+)?(?:10[4-9]|4[01](?:\.\d)?)\b",
    ]),
    ("urgent", "abdominal", "Severe abdominal pain should be evaluated today.", [
        r"(?:severe|worst|excruciating|unbearable)\s+(?:abdominal|stomach|belly)\s+pain",
    ]),
    ("urgent", "general", "Severe pain deserves prompt in-person evaluation.", [
        r"(?:severe|worst|excruciating|unbearable)\s+pain",
    ]),
]

COMPILED = [(lvl, cat, reason, [re.compile(p, re.I) for p in pats]) for lvl, cat, reason, pats in RULES]
RANK = {"none": 0, "urgent": 1, "emergency": 2, "crisis": 2}


@dataclass
class TriageResult:
    level: str = "none"                 # none | urgent | emergency | crisis
    categories: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    matched: list[str] = field(default_factory=list)

    @property
    def flagged(self) -> bool:
        return self.level != "none"

    def headline(self) -> str:
        return {
            "emergency": "This may be a medical emergency. Call 911 (or your local emergency number) now.",
            "crisis": "You are not alone. Please reach out for help right now: call or text 988, or call 911 if you are in danger.",
            "urgent": "These symptoms should be checked by a clinician today. Contact your doctor or visit urgent care.",
        }.get(self.level, "")

    def to_dict(self) -> dict:
        return {"level": self.level, "headline": self.headline(), "categories": self.categories,
                "reasons": self.reasons, "matched": self.matched}


def _negated(text: str, start: int) -> bool:
    window = text[max(0, start - 30):start].lower()
    # Only the clause right before the match: "no fever, but chest pain" is still flagged.
    window = re.split(r"[.,;!?]|\bbut\b", window)[-1]
    return re.search(rf"\b{NEGATIONS}\b(?:\s+\w+){{0,3}}\s*$", window) is not None


def assess(text: str, discomfort: int | None = None, location: str = "") -> TriageResult:
    result = TriageResult()
    blob = f"{text or ''} {location or ''}"

    def bump(level, cat, reason, match=""):
        if RANK[level] > RANK[result.level] or (level == "crisis" and result.level == "emergency"):
            result.level = level
        if cat not in result.categories:
            result.categories.append(cat)
            result.reasons.append(reason)
        if match:
            result.matched.append(match)

    for level, cat, reason, patterns in COMPILED:
        for p in patterns:
            for m in p.finditer(blob):
                if not _negated(blob, m.start()):
                    bump(level, cat, reason, m.group(0))
                    break

    if discomfort is not None:
        loc = (location or "").lower()
        if discomfort >= 7 and re.search(r"chest|heart", loc):
            bump("emergency", "cardiac", "High-intensity chest discomfort needs immediate evaluation.")
        elif discomfort >= 9:
            bump("urgent", "general", f"A discomfort rating of {discomfort}/10 is very high.")
    return result


def guardrail_instruction(t: TriageResult) -> str:
    if not t.flagged:
        return ""
    return (
        f"SAFETY ALERT ({t.level.upper()}): the patient's message contains red-flag symptoms "
        f"({', '.join(t.categories)}). Begin your reply by clearly and calmly telling them: {t.headline()} "
        "Keep the rest brief, give simple safety steps while they wait for help, do not attempt a diagnosis, "
        "and do not suggest waiting to see if it improves."
    )
