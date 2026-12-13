"""Offline Q&A: scripted Spark replies, refusal paths, no credentials."""

import json
from uuid import UUID

import pytest

from app.qa import (
    QAError,
    answer_question,
    validate_answer_response,
    validate_answer_verdict,
)
from app.questions import QuestionContext

CHUNK_A = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
CHUNK_B = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
FOREIGN = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")

CONTENT_A = (
    "Photosynthesis converts light into chemical energy in chloroplasts. "
    "Light-dependent reactions run in the thylakoid membranes and split water, "
    "releasing oxygen."
)
CONTENT_B = (
    "The Calvin cycle fixes carbon dioxide into sugar in the stroma. "
    "It consumes ATP and NADPH produced by the light-dependent reactions."
)
QUOTE_A = "Light-dependent reactions run in the thylakoid membranes"

CONTEXTS = [
    QuestionContext(chunk_id=CHUNK_A, page_number=1, paragraph_number=None, content=CONTENT_A),
    QuestionContext(chunk_id=CHUNK_B, page_number=2, paragraph_number=None, content=CONTENT_B),
]
BY_ID = {context.chunk_id: context for context in CONTEXTS}


def answer_reply(answerable, answer="", claims=()):
    return json.dumps({"answerable": answerable, "answer": answer, "claims": list(claims)})


def claim(text, chunk_id, quote):
    return {"text": text, "evidence": [{"chunk_id": str(chunk_id), "quote": quote}]}


def verdict_reply(supported=True, count=1):
    return json.dumps(
        {
            "answer_supported": supported,
            "answer_issue": "",
            "claims": [
                {"index": index, "supported": supported, "issue": ""}
                for index in range(count)
            ],
        }
    )


VALID_CLAIMS = [claim("Light reactions run in thylakoid membranes.", CHUNK_A, QUOTE_A)]


class FakeClient:
    def __init__(self, answers, verdicts=None):
        self.answers = list(answers)
        self.verdicts = list(verdicts or [])
        self.answer_prompts = []
        self.verdict_prompts = []

    def complete_answer(self, *, system, user):
        self.answer_prompts.append(user)
        outcome = self.answers[min(len(self.answer_prompts) - 1, len(self.answers) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def complete_answer_verdict(self, *, system, user):
        self.verdict_prompts.append(user)
        outcome = self.verdicts[min(len(self.verdict_prompts) - 1, len(self.verdicts) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_supported_answer_carries_verified_citations():
    client = FakeClient(
        [answer_reply(True, "They run in the thylakoid membranes.", VALID_CLAIMS)],
        [verdict_reply(True)],
    )
    answered = answer_question(CONTEXTS, "Where do light reactions run?", language="en", client=client)
    assert answered.status == "answered"
    assert answered.claims[0].evidence[0].chunk_id == CHUNK_A
    assert answered.claims[0].evidence[0].page_number == 1
    assert len(client.answer_prompts) == 1


def test_refusal_returns_localized_text_without_evidence():
    client = FakeClient([answer_reply(False)], [])
    refused = answer_question(CONTEXTS, "Who won the war?", language="en", client=client)
    assert refused.status == "outside_source"
    assert refused.claims == ()
    assert "couldn't find" in refused.answer
    assert client.verdict_prompts == []


def test_hindi_answer_keeps_original_english_quotes():
    answered, issues = validate_answer_response(
        json.loads(answer_reply(
            True,
            "प्रकाश अभिक्रियाएँ थायलाकोइड झिल्ली में होती हैं।",
            [claim("प्रकाश अभिक्रियाएँ थायलाकोइड में होती हैं।", CHUNK_A, QUOTE_A)],
        )),
        BY_ID, language="hi",
    )
    assert issues == [] and answered is not None
    assert answered.claims[0].evidence[0].quote == QUOTE_A


@pytest.mark.parametrize(
    "answer,claims,issue",
    [
        ("", [claim("Text here.", CHUNK_A, QUOTE_A)], "non-blank answer"),
        ("Answer here.", [], "at least one cited claim"),
        (
            "Answer here.",
            [claim("Text here.", FOREIGN, QUOTE_A)],
            "outside the supplied material",
        ),
        (
            "Answer here.",
            [claim("Text here.", CHUNK_A, "plants eat sunshine")],
            "not verbatim",
        ),
        ("Answer here.", [claim("   ", CHUNK_A, QUOTE_A)], "blank claim"),
    ],
)
def test_answer_validation_rejections(answer, claims, issue):
    answered, issues = validate_answer_response(
        json.loads(answer_reply(True, answer, claims)), BY_ID, language="en"
    )
    assert answered is None
    assert any(issue in reported for reported in issues), issues


def test_retry_recovers_then_exhaustion_refuses():
    client = FakeClient(
        [
            answer_reply(True, "They run there.", []),
            answer_reply(True, "They run in the thylakoid membranes.", VALID_CLAIMS),
        ],
        [verdict_reply(True)],
    )
    answered = answer_question(CONTEXTS, "Where?", language="en", client=client)
    assert answered.status == "answered"
    assert len(client.answer_prompts) == 2

    failing = FakeClient(["not json", "{bad"], [])
    refused = answer_question(CONTEXTS, "Where?", language="en", client=failing)
    assert refused.status == "outside_source"
    assert refused.claims == ()
    assert len(failing.answer_prompts) == 2


def test_verifier_rejection_leads_to_refusal():
    client = FakeClient(
        [answer_reply(True, "They run in the thylakoid membranes.", VALID_CLAIMS)] * 2,
        [verdict_reply(False)] * 2,
    )
    refused = answer_question(CONTEXTS, "Where?", language="en", client=client)
    assert refused.status == "outside_source"
    assert len(client.verdict_prompts) == 2


def test_invalid_envelope_retries_and_unavailable_propagates():
    client = FakeClient(
        [
            QAError("qa_invalid", "unusable"),
            answer_reply(True, "They run in the thylakoid membranes.", VALID_CLAIMS),
        ],
        [verdict_reply(True)],
    )
    answered = answer_question(CONTEXTS, "Where?", language="en", client=client)
    assert answered.status == "answered"

    down = FakeClient([QAError("qa_unavailable", "down")], [])
    with pytest.raises(QAError) as error:
        answer_question(CONTEXTS, "Where?", language="en", client=down)
    assert error.value.code == "qa_unavailable"
    assert len(down.answer_prompts) == 1


def test_empty_context_refuses_without_model_calls():
    client = FakeClient([], [])
    refused = answer_question([], "Anything?", language="en", client=client)
    assert refused.status == "outside_source"
    assert client.answer_prompts == []


def test_verdict_indices_must_cover_claims():
    supported, issues = validate_answer_verdict(json.loads(verdict_reply(True, 2)), 2)
    assert (supported, issues) == (True, [])
    supported, issues = validate_answer_verdict(json.loads(verdict_reply(True, 1)), 2)
    assert supported is None and issues == ["verdict: claim indices do not match the candidate"]
    supported, issues = validate_answer_verdict(json.loads(verdict_reply(False, 1)), 1)
    assert supported is False
    assert "claim 0 is not supported" in issues


def test_qa_rejects_bad_input():
    client = FakeClient([], [])
    with pytest.raises(ValueError):
        answer_question(CONTEXTS, "Where?", language="fr", client=client)
    with pytest.raises(ValueError):
        answer_question(CONTEXTS, "   ", language="en", client=client)
    with pytest.raises(ValueError):
        answer_question([CONTEXTS[0], CONTEXTS[0]], "Where?", language="en", client=client)


def test_wrapped_pdf_whitespace_resolves_to_exact_verbatim_slice():
    wrapped = QuestionContext(
        chunk_id=CHUNK_A,
        page_number=2,
        paragraph_number=None,
        content="Cooperative eviction assigns each storage\nnode a bounded freshness lease.",
    )
    answered, issues = validate_answer_response(
        json.loads(
            answer_reply(
                True,
                "Each node holds a bounded freshness lease.",
                [
                    claim(
                        "Each node holds a bounded freshness lease.",
                        CHUNK_A,
                        "Cooperative eviction assigns each storage node a bounded freshness lease.",
                    )
                ],
            )
        ),
        {CHUNK_A: wrapped},
        language="en",
    )
    assert issues == []
    assert answered is not None
    assert answered.claims[0].evidence[0].quote == (
        "Cooperative eviction assigns each storage\nnode a bounded freshness lease."
    )