"""Offline adaptive difficulty, prompt deduplication, and seam tests."""

import json
from contextlib import nullcontext
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.contracts import QuestionRequest
from app.indexing import (
    AdaptationState,
    apply_adaptation_step,
    create_question,
    project_question,
    store_question,
)
from app.questions import (
    GeneratedQuestion,
    QuestionContext,
    QuestionError,
    RubricCriterion,
    RubricEvidence,
    generate_question,
    generation_system,
    is_duplicate_prompt,
    normalize_prompt,
    render_question_context,
    render_verdict_request,
    verifier_system,
)
from app.routes import _topic_difficulty

DOC = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
OWNER = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
TOPIC = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
CHUNK_A = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")
CHUNK_B = UUID("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")

CONTENT_A = (
    "Photosynthesis converts light into chemical energy in chloroplasts. "
    "Light-dependent reactions run in the thylakoid membranes and split water, "
    "releasing oxygen."
)
CONTENT_B = (
    "The Calvin cycle fixes carbon dioxide into sugar in the stroma. "
    "It consumes ATP and NADPH produced by the light-dependent reactions."
)
CONTEXTS = [
    QuestionContext(chunk_id=CHUNK_A, page_number=1, paragraph_number=None, content=CONTENT_A),
    QuestionContext(chunk_id=CHUNK_B, page_number=2, paragraph_number=None, content=CONTENT_B),
]


def _reply(prompt: str, chunk_id: UUID = CHUNK_A, quote: str = "split water, releasing oxygen") -> str:
    return json.dumps(
        {
            "rubric_version": "v1",
            "prompt": prompt,
            "criteria": [
                {
                    "id": "c1",
                    "concept": "Light reactions occur in thylakoid membranes",
                    "weight": 60,
                    "evidence": [
                        {
                            "chunk_id": str(CHUNK_A),
                            "quote": "Light-dependent reactions run in the thylakoid membranes",
                        }
                    ],
                },
                {
                    "id": "c2",
                    "concept": "Relevant process detail from source",
                    "weight": 40,
                    "evidence": [{"chunk_id": str(chunk_id), "quote": quote}],
                },
            ],
        }
    )


def _verdict(supported: bool = True) -> str:
    return json.dumps(
        {
            "question_supported": supported,
            "question_issue": "",
            "criteria": [
                {"id": "c1", "supported": supported, "issue": ""},
                {"id": "c2", "supported": supported, "issue": ""},
            ],
        }
    )


class ScriptedClient:
    def __init__(self, questions, verdicts=()):
        self.questions = list(questions)
        self.verdicts = list(verdicts)
        self.question_systems: list[str] = []
        self.question_users: list[str] = []
        self.verdict_systems: list[str] = []
        self.verdict_users: list[str] = []

    def complete_question(self, *, system: str, user: str) -> str:
        self.question_systems.append(system)
        self.question_users.append(user)
        outcome = self.questions[min(len(self.question_users) - 1, len(self.questions) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def complete_verdict(self, *, system: str, user: str) -> str:
        self.verdict_systems.append(system)
        self.verdict_users.append(user)
        outcome = self.verdicts[min(len(self.verdict_users) - 1, len(self.verdicts) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_adaptation_transitions_boundaries_and_clamping():
    state = AdaptationState()
    assert state == AdaptationState(difficulty="medium", high_streak=0, low_streak=0)

    # 80 raises after two distinct steps and resets high streak.
    state = apply_adaptation_step(state, 80)
    assert state == AdaptationState(difficulty="medium", high_streak=1, low_streak=0)
    state = apply_adaptation_step(state, 80)
    assert state == AdaptationState(difficulty="hard", high_streak=0, low_streak=0)

    # Third 80 clamps at hard and does not immediately trigger another change.
    state = apply_adaptation_step(state, 95)
    assert state == AdaptationState(difficulty="hard", high_streak=1, low_streak=0)
    state = apply_adaptation_step(state, 100)
    assert state == AdaptationState(difficulty="hard", high_streak=0, low_streak=0)

    # 59 counts as low; 60 and 79 reset both streaks and hold level.
    state = apply_adaptation_step(state, 59)
    assert state == AdaptationState(difficulty="hard", high_streak=0, low_streak=1)
    state = apply_adaptation_step(state, 60)
    assert state == AdaptationState(difficulty="hard", high_streak=0, low_streak=0)
    state = apply_adaptation_step(state, 85)
    assert state == AdaptationState(difficulty="hard", high_streak=1, low_streak=0)
    state = apply_adaptation_step(state, 79)
    assert state == AdaptationState(difficulty="hard", high_streak=0, low_streak=0)

    # Two < 60 (including numeric 0) step down; third < 60 does not double-drop.
    state = apply_adaptation_step(state, 59.99)
    state = apply_adaptation_step(state, 0.0)
    assert state == AdaptationState(difficulty="medium", high_streak=0, low_streak=0)
    state = apply_adaptation_step(state, 0)
    assert state == AdaptationState(difficulty="medium", high_streak=0, low_streak=1)
    state = apply_adaptation_step(state, 20)
    assert state == AdaptationState(difficulty="easy", high_streak=0, low_streak=0)
    state = apply_adaptation_step(state, 0)
    state = apply_adaptation_step(state, 0)
    assert state == AdaptationState(difficulty="easy", high_streak=0, low_streak=0)


def test_null_mixed_and_repeat_question_do_not_change_level():
    state = AdaptationState(difficulty="medium", high_streak=0, low_streak=0)

    # Null scores leave level and streaks untouched.
    state = apply_adaptation_step(state, 85)
    state = apply_adaptation_step(state, None)
    assert state == AdaptationState(difficulty="medium", high_streak=1, low_streak=0)
    state = apply_adaptation_step(state, 90)
    assert state == AdaptationState(difficulty="hard", high_streak=0, low_streak=0)

    # Repeat attempt on same question never advances difficulty or streaks.
    after_repeat = apply_adaptation_step(state, 0, already_counted=True)
    after_repeat = apply_adaptation_step(after_repeat, 0, already_counted=True)
    assert after_repeat == state

    # Mixed outcomes alternate streaks without level change.
    mixed = AdaptationState(difficulty="medium", high_streak=0, low_streak=0)
    for score in (85, 55, 85, 55, 90, 70, 40):
        mixed = apply_adaptation_step(mixed, score)
        assert mixed.difficulty == "medium"


@pytest.mark.parametrize("difficulty", ("easy", "medium", "hard"))
@pytest.mark.parametrize("kind", ("causal", "counterfactual", "paraphrase", "error_diagnosis"))
@pytest.mark.parametrize("language", ("en", "hi"))
def test_all_difficulties_kinds_and_languages_validate(difficulty, kind, language):
    prompt = (
        "प्रकाश संश्लेषण में जल कैसे विभाजित होता है?"
        if language == "hi"
        else "How do light-dependent reactions release oxygen from water?"
    )
    client = ScriptedClient([_reply(prompt)], [_verdict(True)])
    generated = generate_question(
        CONTEXTS, kind=kind, language=language, difficulty=difficulty, client=client
    )
    assert generated.difficulty == difficulty
    assert generated.kind == kind
    assert generated.language == language
    assert f"Target difficulty is {difficulty}" in generation_system(kind, language, difficulty)
    assert f"target difficulty is {difficulty}" in verifier_system(kind, difficulty)
    assert f"({kind}, {language}, {difficulty})" in render_verdict_request(
        generated, {c.chunk_id: c for c in CONTEXTS}
    )


def test_hard_question_requiring_outside_facts_still_abstains():
    client = ScriptedClient(
        [_reply("What outside catalyst is needed beyond the text?")] * 2,
        [_verdict(False), _verdict(False)],
    )
    with pytest.raises(QuestionError) as error:
        generate_question(
            CONTEXTS, kind="counterfactual", language="en", difficulty="hard", client=client
        )
    assert error.value.code == "question_abstained"
    assert len(client.verdict_users) == 2


def test_invalid_difficulty_and_client_supplied_difficulty_rejected():
    with pytest.raises(ValueError):
        generate_question(
            CONTEXTS, kind="causal", language="en", difficulty="expert",
            client=ScriptedClient([], []),
        )
    with pytest.raises(ValidationError):
        QuestionRequest.model_validate(
            {
                "document_id": str(DOC),
                "topic_id": str(TOPIC),
                "kind": "causal",
                "language": "en",
                "difficulty": "hard",
            }
        )


def test_prompt_normalization_and_duplicate_detection():
    prior = ["Why do plants release oxygen during photosynthesis?"]
    assert normalize_prompt("  WHY   do plants release oxygen?! ") == "why do plants release oxygen"
    assert is_duplicate_prompt("Why do plants release oxygen during photosynthesis?!", prior)
    assert is_duplicate_prompt("Can you explain why plants release oxygen during photosynthesis?", prior)
    assert is_duplicate_prompt("Why does a plant release oxygen during photosynthesis?", prior)

    # Hindi combining vowel signs (matras) remain intact and duplicates are caught.
    hi_prior = ["अपने शब्दों में प्रकाश संश्लेषण समझाइए।"]
    assert "प्रकाश" in normalize_prompt("प्रकाश संश्लेषण!")
    assert is_duplicate_prompt("प्रकाश संश्लेषण को अपने शब्दों में बताइए?", hi_prior)

    # Substantively distinct questions on the same topic are allowed.
    distinct = [
        "What is the role of ATP in the Calvin cycle?",
        "What would happen to the Calvin cycle if light reactions stopped?",
    ]
    assert not is_duplicate_prompt("What is the role of NADPH in the Calvin cycle?", [distinct[0]])
    assert not is_duplicate_prompt(distinct[1], prior)


def test_duplicate_triggers_bounded_retry_and_exhaustion_abstains():
    recent = ["Why do plants release oxygen during photosynthesis?"]

    # Attempt 1 duplicates (harmless reword), attempt 2 returns distinct question.
    client = ScriptedClient(
        [
            _reply("Can you explain why plants release oxygen during photosynthesis?"),
            _reply("How does the Calvin cycle use ATP and NADPH in the stroma?", CHUNK_B, "consumes ATP and NADPH"),
        ],
        [_verdict(True)],
    )
    generated = generate_question(
        CONTEXTS, kind="causal", language="en", difficulty="medium",
        recent_prompts=recent, client=client,
    )
    assert "Calvin cycle" in generated.prompt
    assert len(client.question_users) == 2
    assert len(client.verdict_users) == 1
    assert "Previously asked questions for this topic" in client.question_users[0]
    assert "substantively different question" in client.question_users[1]

    # Exhausted source: both attempts return duplicates -> abstains with 0 verifier calls.
    exhausted = ScriptedClient(
        [
            _reply("Why do plants release oxygen during photosynthesis?"),
            _reply("Explain why plants release oxygen during photosynthesis."),
        ],
        [_verdict(True)],
    )
    with pytest.raises(QuestionError) as error:
        generate_question(
            CONTEXTS, kind="causal", language="en", difficulty="hard",
            recent_prompts=recent, client=exhausted,
        )
    assert error.value.code == "question_abstained"
    assert len(exhausted.question_users) == 2
    assert exhausted.verdict_users == []
    assert render_question_context(CONTEXTS) == render_question_context(CONTEXTS, recent_prompts=())


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakeConn:
    def __init__(self, *, difficulty="hard", recent_prompts=()):
        self.difficulty = difficulty
        self.recent_prompts = list(recent_prompts)
        self.inserts: list[tuple[str, tuple]] = []
        self.committed = False

    def transaction(self):
        return nullcontext()

    def commit(self):
        self.committed = True

    def execute(self, sql: str, params=()):
        normalized = " ".join(sql.split()).lower()
        if "from public.topics" in normalized and "select title" in normalized:
            return _FakeResult([("Photosynthesis",)])
        if "from public.topic_evidence" in normalized:
            return _FakeResult(
                [
                    (CHUNK_A, 1, None, CONTENT_A),
                    (CHUNK_B, 2, None, CONTENT_B),
                ]
            )
        if "from public.mastery" in normalized:
            return _FakeResult([(self.difficulty,)] if self.difficulty else [])
        if "from public.questions" in normalized and "select prompt" in normalized:
            return _FakeResult([(p,) for p in self.recent_prompts])
        if "from public.documents" in normalized and "for update" in normalized:
            return _FakeResult([(DOC,)])
        if "from public.topics" in normalized and "for update" in normalized:
            return _FakeResult([(TOPIC,)])
        if "from public.chunks" in normalized:
            return _FakeResult([(CHUNK_A,), (CHUNK_B,)])
        if normalized.startswith(
            ("insert into public.questions", "insert into private.question_rubrics")
        ):
            self.inserts.append((normalized, params))
            return _FakeResult([])
        raise AssertionError(f"Unexpected SQL: {sql}")


def test_seam_selects_server_difficulty_and_rejects_duplicate_before_insert():
    conn = _FakeConn(
        difficulty="hard",
        recent_prompts=["Why do plants release oxygen during photosynthesis?"],
    )
    client = ScriptedClient(
        [_reply("How does the Calvin cycle consume ATP and NADPH?", CHUNK_B, "consumes ATP and NADPH")],
        [_verdict(True)],
    )
    dto = create_question(
        conn,  # type: ignore[arg-type]
        document_id=DOC,
        owner_id=OWNER,
        topic_id=TOPIC,
        kind="causal",
        language="en",
        client=client,
    )
    assert dto.difficulty == "hard"
    assert conn.committed is True
    assert len(conn.inserts) == 2
    assert "hard" in conn.inserts[0][1]

    # Direct store_question rejects duplicate normalized prompt before inserting any row.
    conn_dup = _FakeConn(
        difficulty="medium",
        recent_prompts=["Why do plants release oxygen during photosynthesis?"],
    )
    dup_question = GeneratedQuestion(
        kind="causal",
        language="en",
        difficulty="medium",
        prompt="Can you explain why plants release oxygen during photosynthesis?",
        criteria=(
            RubricCriterion(
                id="c1",
                concept="Water splitting releases oxygen",
                weight=100,
                evidence=(RubricEvidence(chunk_id=CHUNK_A, quote="split water, releasing oxygen", page_number=1, paragraph_number=None),),
            ),
        ),
    )
    with pytest.raises(QuestionError) as error:
        store_question(
            conn_dup,  # type: ignore[arg-type]
            document_id=DOC,
            owner_id=OWNER,
            topic_id=TOPIC,
            question=dup_question,
        )
    assert error.value.code == "question_abstained"
    assert conn_dup.inserts == []


def test_route_topic_difficulty_handles_embedded_shapes_and_dto():
    assert _topic_difficulty({"mastery": None}) == "medium"
    assert _topic_difficulty({"mastery": []}) == "medium"
    assert _topic_difficulty({"mastery": {"difficulty": "hard"}}) == "hard"
    assert _topic_difficulty({"mastery": [{"difficulty": "easy"}]}) == "easy"
    dto = project_question(
        question_id=UUID("11111111-1111-4111-8111-111111111111"),
        document_id=DOC,
        topic_id=TOPIC,
        kind="paraphrase",
        language="en",
        difficulty="easy",
        prompt="Explain in your own words how water is split.",
    )
    assert dto.difficulty == "easy"
