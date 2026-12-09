import pytest

import triage


@pytest.mark.parametrize("text,level,category", [
    ("I have chest pain", "emergency", "cardiac"),
    ("there's a lot of pressure in my chest", "emergency", "cardiac"),
    ("I can't breathe properly", "emergency", "respiratory"),
    ("my face is drooping and I have slurred speech", "emergency", "neurological"),
    ("sudden weakness on one side", "emergency", "neurological"),
    ("worst headache of my life", "emergency", "neurological"),
    ("my throat is closing after eating peanuts", "emergency", "allergic"),
    ("I've been coughing up blood", "emergency", "bleeding"),
    ("I want to kill myself", "crisis", "mental_health"),
    ("I took too many pills", "emergency", "poisoning"),
    ("severe stomach pain since last night", "urgent", "abdominal"),
])
def test_red_flags_detected(text, level, category):
    r = triage.assess(text)
    assert r.level == level
    assert category in r.categories
    assert r.headline()


@pytest.mark.parametrize("text", [
    "I have a mild headache",
    "no chest pain, just a runny nose",
    "I don't have chest pain anymore",
    "what do my cholesterol results mean?",
    "",
])
def test_benign_or_negated_not_flagged(text):
    assert triage.assess(text).level == "none"


def test_negation_only_covers_its_own_clause():
    assert triage.assess("I have no fever, but chest tightness").level == "emergency"


@pytest.mark.parametrize("score,location,level", [
    (8, "Chest", "emergency"),
    (7, "chest", "emergency"),
    (9, "Back", "urgent"),
    (10, "", "urgent"),
    (5, "Back", "none"),
    (6, "Chest", "none"),
])
def test_slider_checkins(score, location, level):
    assert triage.assess("", score, location).level == level


def test_guardrail_instruction():
    assert triage.guardrail_instruction(triage.assess("hello")) == ""
    msg = triage.guardrail_instruction(triage.assess("chest pain"))
    assert "911" in msg and "EMERGENCY" in msg
