"""Offline topic validation over scripted Spark replies (no credentials)."""

import json
from uuid import UUID

import pytest

from app.retrieval.errors import RetrievalError
from app.topics import TopicContext, extract_topics, validate_topic_response

CHUNK_A = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
CHUNK_B = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
FOREIGN = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")

CONTEXTS = [
    TopicContext(
        chunk_id=CHUNK_A,
        locator="page 1",
        content="Photosynthesis converts light into chemical energy in chloroplasts.",
    ),
    TopicContext(
        chunk_id=CHUNK_B,
        locator="page 2",
        content="Mitochondria produce ATP through cellular respiration.",
    ),
]
BY_ID = {context.chunk_id: context for context in CONTEXTS}


def reply(topics):
    return json.dumps({"topics": topics})


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.prompts = []

    def complete_topics(self, *, system, user):
        self.prompts.append(user)
        outcome = self.script[min(len(self.prompts) - 1, len(self.script) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def valid_script():
    return [
        reply(
            [
                {
                    "title": "Photosynthesis",
                    "evidence": [
                        {
                            "chunk_id": str(CHUNK_A),
                            "quote": "Photosynthesis converts light into chemical energy",
                        }
                    ],
                },
                {
                    "title": "Respiration",
                    "evidence": [
                        {
                            "chunk_id": str(CHUNK_B),
                            "quote": "Mitochondria produce ATP through cellular respiration.",
                        }
                    ],
                },
            ]
        )
    ]


def test_valid_output_yields_grounded_topics():
    topics = extract_topics(CONTEXTS, client=FakeClient(valid_script()))
    assert [(topic.title, len(topic.evidence)) for topic in topics] == [
        ("Photosynthesis", 1),
        ("Respiration", 1),
    ]
    assert topics[0].evidence[0][0] == CHUNK_A


def test_unknown_ids_retry_once_with_positional_feedback():
    client = FakeClient(
        [
            reply(
                [
                    {
                        "title": "Bad evidence",
                        "evidence": [{"chunk_id": str(FOREIGN), "quote": "Photosynthesis"}],
                    }
                ]
            ),
            *valid_script(),
        ]
    )
    topics = extract_topics(CONTEXTS, client=client)
    assert len(topics) == 2
    assert len(client.prompts) == 2
    assert "outside the supplied material" in client.prompts[1]
    assert str(FOREIGN) not in client.prompts[1]


def test_malformed_replies_retry_then_fail_typed():
    client = FakeClient(["not json", "{still not json"])
    with pytest.raises(RetrievalError) as error:
        extract_topics(CONTEXTS, client=client)
    assert error.value.code == "topic_failed"
    assert len(client.prompts) == 2


def test_nonverbatim_quotes_are_rejected_without_echo():
    topics, issues = validate_topic_response(
        {
            "topics": [
                {
                    "title": "Invented",
                    "evidence": [{"chunk_id": str(CHUNK_A), "quote": "plants eat sunlight"}],
                }
            ]
        },
        BY_ID,
    )
    assert topics is None
    assert issues == ["topic 1 evidence 1: quote is not verbatim from the cited chunk"]


def test_duplicates_deduplicated_and_schema_issues_stay_type_only():
    topics, _ = validate_topic_response(
        json.loads(
            reply(
                [
                    {
                        "title": "Photosynthesis",
                        "evidence": [
                            {"chunk_id": str(CHUNK_A), "quote": "Photosynthesis"},
                            {"chunk_id": str(CHUNK_A), "quote": "Photosynthesis"},
                        ],
                    },
                    {
                        "title": "photosynthesis ",
                        "evidence": [{"chunk_id": str(CHUNK_A), "quote": "light"}],
                    },
                ]
            )
        ),
        BY_ID,
    )
    assert [(topic.title, len(topic.evidence)) for topic in topics] == [("Photosynthesis", 1)]
    _, issues = validate_topic_response(
        {"topics": [{"title": "x" * 121, "evidence": []}]}, BY_ID
    )
    assert "x" * 121 not in " ".join(issues)
    assert any(issue.startswith("topics.0.title:") for issue in issues)


def test_transport_failures_propagate_without_retry():
    client = FakeClient([RetrievalError("topic_unavailable", "down")])
    with pytest.raises(RetrievalError) as error:
        extract_topics(CONTEXTS, client=client)
    assert error.value.code == "topic_unavailable"
    assert len(client.prompts) == 1


def test_topic_input_bounds_validate():
    with pytest.raises(ValueError):
        extract_topics([], client=FakeClient(valid_script()))
    with pytest.raises(ValueError):
        extract_topics(CONTEXTS, client=FakeClient(valid_script()), max_topics=99)


def test_invalid_envelope_retries_once_and_recovers():
    client = FakeClient(
        [
            RetrievalError("topic_invalid", "Topic extraction returned an unusable reply."),
            *valid_script(),
        ]
    )
    topics = extract_topics(CONTEXTS, client=client)
    assert len(topics) == 2
    assert len(client.prompts) == 2
    assert "incomplete or cut off" in client.prompts[1]


def test_repeated_invalid_envelope_propagates_topic_invalid():
    client = FakeClient(
        [
            RetrievalError("topic_invalid", "Topic extraction returned an unusable reply."),
            RetrievalError("topic_invalid", "Topic extraction returned an unusable reply."),
        ]
    )
    with pytest.raises(RetrievalError) as error:
        extract_topics(CONTEXTS, client=client)
    assert error.value.code == "topic_invalid"
    assert len(client.prompts) == 2


def test_wrapped_pdf_whitespace_resolves_to_exact_verbatim_slice():
    wrapped = TopicContext(
        chunk_id=CHUNK_A,
        locator="page 2",
        content="Cooperative eviction assigns each storage\nnode a bounded freshness lease.",
    )
    topics, issues = validate_topic_response(
        json.loads(
            reply(
                [
                    {
                        "title": "Cooperative Eviction",
                        "evidence": [
                            {
                                "chunk_id": str(CHUNK_A),
                                "quote": "Cooperative eviction assigns each storage node a bounded freshness lease.",
                            }
                        ],
                    }
                ]
            )
        ),
        {CHUNK_A: wrapped},
    )
    assert issues == []
    assert topics is not None
    assert topics[0].evidence[0][1] == (
        "Cooperative eviction assigns each storage\nnode a bounded freshness lease."
    )
