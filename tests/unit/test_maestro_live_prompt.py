"""Les règles de GPT-Live en mode assistant : Maestro est une seule entité, qui vouvoie (2026-12-12).

Du 8 au 12/12/2026, 14 accusés sur 37 disaient « je transmets (à l'assistant) », « je lui demande », et la voix
tutoyait (« je t'écoute » était l'exemple donné par la v1). Ces tests gardent le texte des règles et des notices.
"""

from __future__ import annotations

import re

from jarvis.domain.live_prompt import MAESTRO_LIVE_OPERATING_RULES, MAESTRO_LIVE_PROMPT_ID
from jarvis.runtime.live_delegation import NOT_HEARD_NOTICE, UNAVAILABLE_NOTICE, UNCERTAIN_NOTICE

TUTOIEMENT = re.compile(r"\b(tu|te|toi|ton|ta|tes|t')\b|t'écoute", re.IGNORECASE)


def test_the_rules_are_versioned_past_the_third_party_v1():
    # v3 (maestro-fluid-conversation S4) : la voix converse ; v2 = v1.1 + briefing de Speech.
    assert MAESTRO_LIVE_PROMPT_ID == "maestro.live.assistant.v3.1"


def test_the_speech_texts_given_to_voice_keep_one_entity_and_vous():
    from jarvis.domain.speech_bridge import LIVE_PROGRESS_FRAME, NEUTRAL_ACK_TEXT

    rules = MAESTRO_LIVE_OPERATING_RULES
    assert "at most say that you are waiting" not in rules
    speech_rule = rules[rules.index("Speech keeps your context"):]
    assert "assistant" not in speech_rule.split("At the very start")[0] and "never naming Speech" in speech_rule
    for text in (NEUTRAL_ACK_TEXT, LIVE_PROGRESS_FRAME):
        assert "assistant" not in text and not TUTOIEMENT.search(text), text


def test_maestro_is_one_entity_that_never_says_it_hands_work_over():
    rules = MAESTRO_LIVE_OPERATING_RULES
    assert "ONE single assistant" in rules
    assert "Never say or suggest that you transmit, delegate, relay" in rules
    assert "You are only the voice" not in rules
    assert "went to the assistant" not in rules


def test_maestro_says_vous_and_gives_no_tutoiement_example():
    rules = MAESTRO_LIVE_OPERATING_RULES
    assert 'with "vous", never "tu"' in rules
    quoted = re.findall(r'"([^"]+)"', rules)
    assert [example for example in quoted if TUTOIEMENT.search(example) and example != "tu"] == []
    assert "Ok, très bien" in rules  # cité comme formule à proscrire


def test_the_notices_speak_in_maestro_first_person_with_vous():
    for notice in (UNAVAILABLE_NOTICE, UNCERTAIN_NOTICE, NOT_HEARD_NOTICE):
        assert "assistant" not in notice and "transmis" not in notice
        assert not TUTOIEMENT.search(notice), notice
        assert len(notice.encode("utf-8")) < 500


def test_v3_makes_the_voice_the_conversation_and_keeps_the_delegation_rules():
    """S4 (maestro-fluid-conversation F3-F5) : la voix converse seule, ne délègue que pour lire ou agir."""
    rules = MAESTRO_LIVE_OPERATING_RULES
    for phrase in (
        "You are the conversation",
        "Answer BY YOURSELF",
        "You delegate ONLY in these cases",
        "is NEVER a request and is never delegated",  # acquiescements
        "a yes to your own question or offer",  # confirmation d'une offre = on agit
        "the conversation goes on: you stay available",  # F4
        "it reaches the work in progress",
        "a progress point",  # F5
        "your very first action is the client delegation tool call",  # reste de v2.4
        "is NEVER said without a delegation made in the same turn",
        "you are never silent: confirm in ONE short",  # v3.1
        "Très bien, ce sera fait. Voulez-vous faire autre chose en attendant",
        "Everything the person tells you that is meant for the work is delegated, whole",
        "stay completely silent",
    ):
        assert phrase in rules, phrase
    assert "ONLY in these cases" in rules and "Everything else needs a client delegation" not in rules  # v2.4 retirée
    assert "If you hesitate, delegate" not in rules
