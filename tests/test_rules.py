"""Unit tests for the deterministic rules (no model, no database)."""

from __future__ import annotations

from datetime import datetime

import pytest

from app.domain.messages import MESSAGES, appliance_label, slot_label, t
from app.domain.rules import (
    calling_window_open,
    check_guards,
    detect_language,
    find_away_phrase,
    in_cutoff,
    is_bare_negation,
    is_cost_estimate_question,
    is_valid_menu_key,
    keyword_intent,
    meaningful_text,
    normalize_dtmf,
)
from app.domain.schemas import SLOT_CODES, normalize_slot

# ---------------------------------------------------------------------------
# Urgency and opt-out are detected in English, Hindi and Hinglish
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("There is a burning smell from the AC", "burning smell"),
        ("The microwave is sparking", "sparking"),
        ("smoke is coming out of the geyser", "smoke"),
        ("AC se burning smell aa rahi hai", "burning smell"),
        ("fridge mein aag lag gayi", "aag lag"),
        ("wire se chingari nikli", "chingari"),
        ("धुआं निकल रहा है", "धुआं"),
        ("पंखे से आग की बदबू आ रही है", "आग"),
        ("शॉर्ट सर्किट हो गया", "शॉर्ट सर्किट"),
        ("I got an electric shock", "electric shock"),
    ],
)
def test_urgency_phrases_are_detected(text: str, expected: str) -> None:
    guards = check_guards(text)
    assert guards.urgent is True
    assert guards.urgent_phrase == expected


def test_urgency_over_escalates_a_denial_by_design() -> None:
    # Section 14: a keyword rule flags "no burning smell" too; over-escalating is safer.
    assert check_guards("No, there is no burning smell").urgent is True


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Do not call me again", "do not call me"),
        ("Please don't call me", "don't call me"),
        ("Stop calling me", "stop calling me"),
        ("mujhe dobara call mat karo", "dobara call mat"),
        ("phone mat kijiye", "phone mat kijiye"),
        ("मुझे फोन मत करो", "फोन मत करो"),
        ("दोबारा कॉल मत करना", "दोबारा कॉल मत"),
        ("remove my number from your list", "remove my number"),
    ],
)
def test_opt_out_phrases_are_detected(text: str, expected: str) -> None:
    guards = check_guards(text)
    assert guards.opt_out is True
    assert guards.urgent is False
    assert guards.opt_out_phrase == expected


@pytest.mark.parametrize(
    "text",
    [
        "The washing machine is not spinning",
        "Main kal ghar par rahunga",
        "फ्रिज ठंडा नहीं कर रहा",
        "Please reschedule my visit",
        "I confirmed yesterday",
        "The fan makes a noise",
        "profile photo",
    ],
)
def test_guards_do_not_fire_on_ordinary_sentences(text: str) -> None:
    guards = check_guards(text)
    assert guards.urgent is False
    assert guards.opt_out is False


def test_guards_report_both_when_both_occur() -> None:
    guards = check_guards("There is smoke and don't call me again")
    assert guards.urgent is True
    assert guards.opt_out is True


def test_guard_check_handles_empty_text() -> None:
    guards = check_guards(None)
    assert guards.urgent is False and guards.opt_out is False


# ---------------------------------------------------------------------------
# "I will not be home" (contradiction detection)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Actually I won't be home tomorrow",
        "I will not be home at that time",
        "Main kal ghar par nahi rahunga",
        "kal bahar ja raha hoon",
        "कल घर पर नहीं रहूँगा",
    ],
)
def test_away_phrases_are_detected(text: str) -> None:
    assert find_away_phrase(text) is not None


def test_away_phrase_not_detected_in_normal_problem() -> None:
    assert find_away_phrase("The dishwasher is not draining water") is None


# ---------------------------------------------------------------------------
# Cost-estimate guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "How much will it cost to fix my washing machine?",
        "What is the repair cost for my AC?",
        "kitna lagega theek karne mein?",
        "इसे ठीक करने में कितना खर्च आएगा?",
        "Can you give me an estimate?",
        "What are your charges?",
    ],
)
def test_cost_estimate_questions_are_guarded(text: str) -> None:
    assert is_cost_estimate_question(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "What is the visit charge?",
        "What are your service charges?",
        "Please share the price list",
        "विजिट चार्ज कितना है?",
        "Do you repair washing machines?",
        "What are your service timings?",
        "How do I pay after the visit?",
    ],
)
def test_listed_fee_and_non_cost_questions_are_not_guarded(text: str) -> None:
    assert is_cost_estimate_question(text) is False


# ---------------------------------------------------------------------------
# Keypad and text helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [("1", "1"), (" 2 ", "2"), ("7", "7"), ("*", "*"), ("12", None), ("a", None), (None, None)],
)
def test_normalize_dtmf(value: object, expected: str | None) -> None:
    assert normalize_dtmf(value) == expected


def test_menu_keys() -> None:
    assert all(is_valid_menu_key(k) for k in ("1", "2", "3"))
    assert not any(is_valid_menu_key(k) for k in ("7", "0", "4", None, ""))


@pytest.mark.parametrize(
    "text,expected",
    [
        ("drum not spinning", True),
        ("near SBI ATM", True),
        ("पंखा चलता नहीं है", True),
        ("no water", True),
        ("xqzt", False),
        ("asdf", False),
        ("hmm", False),
        ("...", False),
        ("maybe", False),
        ("12", False),
        ("", False),
        ("shayad", False),
    ],
)
def test_meaningful_text(text: str, expected: bool) -> None:
    assert meaningful_text(text) is expected


@pytest.mark.parametrize(
    "text,expected", [("No", True), ("nahi", True), ("नहीं", True), ("No, cancel the visit", False)]
)
def test_is_bare_negation(text: str, expected: bool) -> None:
    assert is_bare_negation(text) is expected


def test_detect_language() -> None:
    assert detect_language("The AC is not cooling") == "en"
    assert detect_language("AC thanda nahi kar raha hai") == "hinglish"
    assert detect_language("पंखा नहीं चल रहा है") == "hi"


def test_calling_window_and_cutoff() -> None:
    assert calling_window_open(datetime(2026, 12, 27, 9, 0)) is True
    assert calling_window_open(datetime(2026, 12, 27, 19, 59)) is True
    assert calling_window_open(datetime(2026, 12, 27, 20, 0)) is False
    assert calling_window_open(datetime(2026, 12, 27, 8, 59)) is False
    assert in_cutoff(datetime(2026, 12, 27, 19, 59)) is False
    assert in_cutoff(datetime(2026, 12, 27, 20, 0)) is True


# ---------------------------------------------------------------------------
# Slot normalisation and messages
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("14-16", "14-16"),
        ("2-4 pm", "14-16"),
        ("2 to 4", "14-16"),
        ("14:00-16:00", "14-16"),
        ("10am-12pm", "10-12"),
        ("afternoon", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_slot(raw: object, expected: str | None) -> None:
    assert normalize_slot(raw) == expected


def test_every_message_exists_in_three_languages() -> None:
    for key, variants in MESSAGES.items():
        assert set(variants) == {"en", "hi", "hinglish"}, key
        for lang in ("en", "hi", "hinglish"):
            text = t(
                key,
                lang,
                key="7",
                appliance="washing machine",
                slot="2 pm to 4 pm",
                wanted="2 pm to 4 pm",
                offered="4 pm to 6 pm",
                slots="10 am to 12 pm",
            )
            assert text and "{" not in text, (key, lang)


def test_labels_are_localised() -> None:
    assert appliance_label("washing_machine", "hi") == "वॉशिंग मशीन"
    assert appliance_label("ceiling_fan", "en") == "ceiling fan"
    assert appliance_label("air_cooler", "hinglish") == "cooler"
    assert slot_label("14-16", "hi") == "दोपहर 2 से शाम 4 बजे"
    assert len(SLOT_CODES) == 4


# ---------------------------------------------------------------------------
# Explicit intent keywords (with negation)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("yes", "confirm"),
        ("haan theek hai", "confirm"),
        ("book kar do", "confirm"),
        ("please cancel the visit", "cancel"),
        ("cancel karo", "cancel"),
        ("reschedule it to the evening", "reschedule"),
        ("don't cancel, yes please come", "confirm"),
        ("not sure", None),
        ("hmm not sure what to say", None),
        ("I am not ok with that", None),
        ("don't cancel", None),
        ("please do not reschedule", None),
        ("maybe later", None),
        ("", None),
    ],
)
def test_keyword_intent_respects_negation(text: str, expected: str | None) -> None:
    assert keyword_intent(text) == expected
