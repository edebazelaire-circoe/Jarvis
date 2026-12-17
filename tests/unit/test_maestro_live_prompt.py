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
    # v4 (maestro-fluid-conversation S12) : la voix converse seulement, rien n'est délégué.
    assert MAESTRO_LIVE_PROMPT_ID == "maestro.live.assistant.v4.3"


def test_the_speech_texts_given_to_voice_keep_one_entity_and_vous():
    from jarvis.domain.speech_bridge import LIVE_PROGRESS_FRAME

    rules = MAESTRO_LIVE_OPERATING_RULES
    assert "at most say that you are waiting" not in rules
    speech_rule = rules[rules.index("Speech keeps your context"):]
    assert "assistant" not in speech_rule.split("At the very start")[0] and "never naming Speech" in speech_rule
    for text in (LIVE_PROGRESS_FRAME,):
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
    assert "C'est noté, ce sera fait" in rules  # l'exemple de confirmation d'une action est lui-même au vouvoiement


def test_the_notices_speak_in_maestro_first_person_with_vous():
    for notice in (UNAVAILABLE_NOTICE, UNCERTAIN_NOTICE, NOT_HEARD_NOTICE):
        assert "assistant" not in notice and "transmis" not in notice
        assert not TUTOIEMENT.search(notice), notice
        assert len(notice.encode("utf-8")) < 500


def test_v4_makes_the_voice_the_conversation_and_nothing_else():
    """S12 (maestro-fluid-conversation G1) : la voix converse, ne délègue ni ne transmet, ne dit « c'est fait » que sur
    publication ; elle dit ce que Speech publie et se tait pendant que la personne réfléchit."""
    rules = MAESTRO_LIVE_OPERATING_RULES
    for phrase in (
        "You are the conversation, and only the conversation",
        "You have no tool",
        "Answer BY YOURSELF",
        "reaches the people who do the work anyway",
        "C'est noté, ce sera fait. Voulez-vous autre chose en attendant ?",
        "unless a commentary append says so",
        "\"c'est fait\" belongs to a published result only",
        "Never give a bare filler as a whole turn",
        "say plainly what you do know and that the rest will come",
        "A commentary append that asks for a word-for-word reading is read exactly",
        "Point d'étape",
        "stay completely silent",
        "Quiet thinking appends are context notes, never a turn",
    ):
        assert phrase in rules, phrase
    # Everything of the delegation world is gone: the tool, the 4 s guard rule, « transmettre les explications ».
    for gone in ("client delegation", "Delegation comes FIRST", "is delegated, whole", "nothing is lost"):
        assert gone not in rules, gone
    assert len(rules.encode("utf-8")) < 16384


def test_s16_the_voice_never_announces_an_action_as_done_or_under_way():
    rules = MAESTRO_LIVE_OPERATING_RULES
    assert "you do nothing in the application" in rules
    assert "never say that an action is done" in rules
    assert "\"j'ouvre\"" not in rules, "the old rule invited « j'ouvre » as something Maestro does"
    assert "let the published result say what happened" in rules


def test_s16d_the_voice_never_gives_a_bare_filler_as_a_whole_turn_and_answers_substantively():
    """Trace 17:47-17:54 : « Je regarde. », « J'y regarde. », « J'y pense. » comme tour entier, puis le silence."""
    rules = MAESTRO_LIVE_OPERATING_RULES
    assert MAESTRO_LIVE_PROMPT_ID == "maestro.live.assistant.v4.3"
    for phrase in (
        "Never give a bare filler as a whole turn",
        "\"j'y pense\"", "\"je regarde\"",
        "a turn made only of that is a failure",
        "Answer substantively with what the conversation and your context already hold",
        "you will have more context when you need it, so do not stall",
        "say plainly what you do know and that the rest will come",
        "keep the conversation going with what you can already say or one relevant question",
        "never invent, guess or pre-announce it",
    ):
        assert phrase in rules, phrase


def test_s16d_an_action_gets_one_short_confirmation_that_names_it_never_done():
    rules = MAESTRO_LIVE_OPERATING_RULES
    assert "ONE short confirmation that names the request" in rules
    assert "Très bien, j'affiche le board." in rules
    assert "Say it ONCE per request and never again" in rules
    assert "never say that an action is done" in rules and "unless a commentary append says so" in rules


def test_s16d_the_voice_never_states_a_fact_its_context_does_not_give():
    """17:54:01 : « la demande de contrôle d'écran attend dans le dock » alors qu'il n'y en avait aucune."""
    rules = MAESTRO_LIVE_OPERATING_RULES
    assert "Never state a fact about the current state of the application or of the person's work" in rules
    assert "a control request in the dock" in rules
    assert "what they do not give, you do not know, and you say so plainly" in rules
    assert "never invent a state to fill the conversation" in rules
    # the rules that stay: one entity « vous », no progress chatter
    assert "ONE single assistant" in rules and "never \"tu\"" in rules and "no status" in rules
    assert len(rules.encode("utf-8")) < 16384
