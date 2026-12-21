import pytest

from meeting_agent.models import SessionCreate
from meeting_agent.services import should_answer


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Alloy, what's our budget?", True),
        ("hey ALLOY when is the demo launch", True),
        ("Alloy tell us the plan", True),
        ("AI notetaker, what's our budget?", False),
        ("AI note taker, what's our budget?", False),
        ("Aloy's AI, what's our budget?", False),
        ("What's our budget?", False),
        ("Superalloy, what's our budget?", False),
        ("Hello Alloy", True),
        ("Alloy", False),
        ("Alloy, will you explain the plan?", True),
        ("Alloy is a guy by the way", False),
        ("Can you tell Alloy that?", False),
        ("What does Alloy think?", False),
        ("What do you think, Alloy?", True),
        ("Alloy, can you tell Aloy the budget changed?", True),
        ("hi aloy what is today's meeting about", True),
        ("Can you tell Aloy that?", False),
        ("Aloy is a guy", False),
    ],
)
def test_only_delegate_name_wakes_bot(text, expected):
    approved, _ = should_answer(text, agent_name="Alloy", owner_name="Aloy")
    assert approved is expected


def test_new_sessions_default_to_alloy():
    assert SessionCreate(title="Demo", owner_name="Aloy").agent_name == "Alloy"


def test_custom_name_and_manual_override_still_work():
    assert should_answer("Nova, when is launch?", agent_name="Nova", owner_name="Aloy")[
        0
    ]
    # Alloy, Aloy and Aloysius are fixed triggers whatever the delegate is called.
    assert should_answer(
        "Alloy, when is launch?", agent_name="Nova", owner_name="Aloy"
    )[0]
    assert not should_answer(
        "Bob, when is launch?", agent_name="Nova", owner_name="Aloy"
    )[0]
    assert should_answer(
        "When is launch?", agent_name="Alloy", owner_name="Aloy", force_answer=True
    )[0]


@pytest.mark.parametrize("text", ["A loy, what's the budget?", "Aloi, when is launch?", "Hey Alloi what's next", "Aloe, what's the plan?"])
def test_common_alloy_mistranscriptions_wake_bot(text):
    assert should_answer(text, agent_name="Alloy", owner_name="Sam")[0]


def test_mistranscribed_name_small_talk_is_social():
    from meeting_agent.meeting_service import social_request
    assert social_request("Aloy, how's it going?", "Alloy")
    assert social_request("A loy, thanks", "Alloy")


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Aloysius, is the shirt free?", True),
        ("Aloysius, was the shirt approved?", True),
        ("Aloysius, has the price changed?", True),
        ("Yes, yes, it's free. Uh, Aloysius, can you tell me if the shirts are free?", True),
        ("Okay. Aloysius, is the shirt free?", True),
        ("Aloysius is the shirt designer.", False),
        ("Aloysius was at the meeting.", False),
        ("Aloysius has the shirts.", False),
        ("Is Aloysius the shirt designer?", False),
        ("She said, 'Aloysius, is the shirt free?'", False),
        ("Maybe I think Aloysius might have something to say about our conference.", False),
        ("Alloy, is the shirt free?", True),
    ],
)
def test_custom_delegate_direct_questions_are_not_third_person_mentions(text, expected):
    approved, _ = should_answer(text, agent_name="Aloysius", owner_name="Aloysius")
    assert approved is expected


@pytest.mark.parametrize("text", ["Aloe, when is the launch?", "A loy, when is the launch?", "Alloi what is the budget"])
def test_common_transcriptions_of_alloy_wake_the_bot(text):
    assert should_answer(text, agent_name="Alloy", owner_name="Aloysius")[0]


def test_name_said_after_a_pause_answers_the_previous_question():
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    from meeting_agent.services import conversation_gate
    session = SimpleNamespace(agent_name="Alloy", owner_name="Aloysius")
    now = datetime.now(UTC)
    question = SimpleNamespace(speaker="Jamie", participant_id="jamie", text="Do you know when is the deadline for the update", spoken_at=now)
    name = SimpleNamespace(speaker="Jamie", participant_id="jamie", text=", Alloy", spoken_at=now + timedelta(seconds=6))
    approved, reason = conversation_gate(", Alloy", speaker="Jamie", participant_id="jamie", session=session, transcript=[question, name], qa_log=[])
    assert (approved, reason) == (True, "late wake name")
    other = SimpleNamespace(speaker="Sam", participant_id="sam", text=", Alloy", spoken_at=now + timedelta(seconds=6))
    # Another speaker saying only the name gets the "I'm here" reply instead.
    assert conversation_gate(", Alloy", speaker="Sam", participant_id="sam", session=session, transcript=[question, other], qa_log=[]) == (True, "bare wake")


@pytest.mark.parametrize("text", ["Aloysius, when is the launch?", "Aloy, when is the launch?", "When is the launch, Aloysius?"])
def test_alloy_aloy_and_aloysius_are_the_trigger_words(text):
    assert should_answer(text, agent_name="Alloy", owner_name="Aloysius")[0]
