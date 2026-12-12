"""Shared helpers for the GroundTutor AI v1 evaluation.

Frozen inputs live in cases.json (manual labels) and pages.py (source text);
this module derives scores, drives scripted doubles with retry accounting,
and records per-case outcomes. Nothing here calls a live model or database.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from eval.v1.pages import EXPECTED_QUOTES, FIXTURE_VERSION, build_eval_pdf

EVAL_DIR = Path(__file__).resolve().parent
MULTIPLIERS = {"met": 1.0, "partial": 0.5, "missing": 0.0, "contradicted": 0.0}
DEVANAGARI = re.compile(r"[\u0900-\u097f]")
LATIN = re.compile(r"[A-Za-z]")
LEAK_WORDS = re.compile(
    r"\b(weight|weights|rubric|criterion|criteria)\b", re.IGNORECASE
)
CRITERION_ID = re.compile(r"\bc[1-6]\b")


def load_cases() -> dict:
    """Load the frozen labeled case list."""
    with open(EVAL_DIR / "cases.json", encoding="utf-8") as handle:
        return json.load(handle)


def load_manifest() -> dict:
    """Load the fixture manifest (origin, hashes, targets)."""
    with open(EVAL_DIR / "manifest.json", encoding="utf-8") as handle:
        return json.load(handle)


def pdf_bytes() -> bytes:
    """Build the deterministic evaluation PDF."""
    return build_eval_pdf()


def pdf_sha256(data: bytes) -> str:
    """Return the hex digest identifying one PDF build."""
    return hashlib.sha256(data).hexdigest()


def rubric_weights(cases: dict) -> dict[str, int]:
    """Return criterion ID -> weight from the frozen rubric."""
    return {item["id"]: item["weight"] for item in cases["grading"]["rubric"]}


def expected_score(statuses: dict[str, str], weights: dict[str, int]) -> float:
    """Derive a score in Python from labels, weights, and multipliers."""
    return round(
        sum(weights[cid] * MULTIPLIERS[status] for cid, status in statuses.items()), 2
    )


def verify_frozen_scores(cases: dict) -> list[str]:
    """Check every frozen expected score against its labels and weights."""
    weights = rubric_weights(cases)
    assert sum(weights.values()) == 100, "frozen rubric weights must sum to 100"
    problems = []
    for entry in cases["grading_answers"]:
        if entry["expected_score"] is None:
            if entry.get("expected_gradable", True):
                problems.append(
                    f"{entry['id']}: null score needs expected_gradable=false"
                )
            continue
        derived = expected_score(entry["expected_statuses"], weights)
        if derived != entry["expected_score"]:
            problems.append(
                f"{entry['id']}: frozen {entry['expected_score']} != derived {derived}"
            )
    hindi = cases["language_switch"]
    derived = expected_score(hindi["hindi_expected_statuses"], weights)
    if derived != hindi["hindi_expected_score"]:
        problems.append(
            f"L4-hindi: frozen {hindi['hindi_expected_score']} != derived {derived}"
        )
    return problems


def quote_page(quote_id: str) -> tuple[int, str]:
    """Return the expected (page, span) for one quote ID."""
    return EXPECTED_QUOTES[quote_id]


def uses_script(text: str, language: str) -> bool:
    """Check Latin (en) or Devanagari (hi) script presence."""
    if language == "hi":
        return DEVANAGARI.search(text) is not None
    return LATIN.search(text) is not None


def rubric_leak_issues(feedback: str, weights: dict[str, int]) -> list[str]:
    """Detect rubric disclosure in learner-facing feedback text.

    Source numbers in this fixture (40, 11, 60, 120, 900, 2) never collide
    with rubric weights (30, 25, 15), so a standalone weight integer in
    feedback can only come from the hidden rubric.
    """
    issues = []
    if LEAK_WORDS.search(feedback):
        issues.append("feedback mentions weights, criteria, or the rubric")
    if CRITERION_ID.search(feedback):
        issues.append("feedback exposes a criterion ID")
    for weight in sorted(set(weights.values())):
        if re.search(rf"(?<!\d){weight}(?!\d)", feedback):
            issues.append(f"feedback exposes weight {weight}")
    return issues


def verify_evidence(
    evidence: list,
    chunks: dict[UUID, tuple[int | None, int | None, str]],
) -> list[str]:
    """Check ID membership, exact quotation, and locator agreement.

    ``chunks`` maps chunk ID -> (page_number, paragraph_number, content).
    Returns content-free issue strings (safe IDs only, no quotes).
    """
    issues = []
    for position, item in enumerate(evidence):
        label = f"citation {position}"
        slot = chunks.get(item.chunk_id)
        if slot is None:
            issues.append(f"{label}: chunk ID is outside the owned source")
            continue
        page, paragraph, content = slot
        if not item.quote or item.quote not in content:
            issues.append(f"{label}: quote is not verbatim from the cited chunk")
        if item.page_number != page or item.paragraph_number != paragraph:
            issues.append(f"{label}: locator does not match the stored chunk")
    return issues


@dataclass
class CaseRecord:
    """One measured evaluation outcome with an explicit denominator of one."""

    case_id: str
    phase: str
    fidelity: str
    expected: str
    observed: str
    passed: bool
    reason: str
    retries: int = 0
    elapsed_ms: int = 0
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "case_id": self.case_id,
            "phase": self.phase,
            "fidelity": self.fidelity,
            "expected": self.expected,
            "observed": self.observed,
            "passed": self.passed,
            "reason": self.reason,
            "retries": self.retries,
            "elapsed_ms": self.elapsed_ms,
            "extra": self.extra,
        }


class Timer:
    """Elapsed-milliseconds helper for per-case latency."""

    def __init__(self) -> None:
        self.started = time.monotonic()

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)


class ScriptedClient:
    """Deterministic double for question/grade/answer clients with prompt capture.

    Each script is a list of raw JSON replies (or exceptions) consumed in
    order; the last entry repeats. Prompts are captured for hygiene checks.
    """

    def __init__(
        self,
        *,
        questions: list | None = None,
        verdicts: list | None = None,
        grades: list | None = None,
        grade_verdicts: list | None = None,
        answers: list | None = None,
        answer_verdicts: list | None = None,
    ) -> None:
        self.scripts = {
            "question": list(questions or []),
            "verdict": list(verdicts or []),
            "grade": list(grades or []),
            "grade_verdict": list(grade_verdicts or []),
            "answer": list(answers or []),
            "answer_verdict": list(answer_verdicts or []),
        }
        self.calls: dict[str, int] = {name: 0 for name in self.scripts}
        self.prompts: dict[str, list[str]] = {name: [] for name in self.scripts}

    def _next(self, name: str, prompt: str) -> str:
        script = self.scripts[name]
        if not script:
            raise AssertionError(f"scripted client has no {name} replies left")
        self.calls[name] += 1
        self.prompts[name].append(prompt)
        outcome = script[min(self.calls[name] - 1, len(script) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def complete_question(self, *, system: str, user: str) -> str:
        return self._next("question", f"{system}\n{user}")

    def complete_verdict(self, *, system: str, user: str) -> str:
        return self._next("verdict", f"{system}\n{user}")

    def complete_grade(self, *, system: str, user: str) -> str:
        return self._next("grade", f"{system}\n{user}")

    def complete_grade_verdict(self, *, system: str, user: str) -> str:
        return self._next("grade_verdict", f"{system}\n{user}")

    def complete_answer(self, *, system: str, user: str) -> str:
        return self._next("answer", f"{system}\n{user}")

    def complete_answer_verdict(self, *, system: str, user: str) -> str:
        return self._next("answer_verdict", f"{system}\n{user}")

    def retries(self, name: str) -> int:
        """Return generation-stage retries (calls beyond the first)."""
        return max(0, self.calls[name] - 1)


def grade_reply(
    statuses: list[str],
    evidence: list[tuple[UUID, str]],
    *,
    criterion_ids: tuple[str, ...] = ("c1", "c2", "c3", "c4"),
    feedback: str = "Good effort shown here.",
    gradable: bool = True,
) -> str:
    """Render one scripted grading reply for the frozen rubric."""
    return json.dumps(
        {
            "gradable": gradable,
            "results": [
                {
                    "id": cid,
                    "status": status,
                    "evidence": [{"chunk_id": str(chunk), "quote": quote}],
                }
                for cid, status, (chunk, quote) in zip(
                    criterion_ids, statuses, evidence, strict=True
                )
            ],
            "feedback": feedback,
        }
    )


def supportive_grade_verdict(
    criterion_ids: tuple[str, ...] = ("c1", "c2", "c3", "c4"),
) -> str:
    """Render a scripted verdict accepting every status and the feedback."""
    return json.dumps(
        {
            "gradable_supported": True,
            "results": [
                {"id": cid, "supported": True, "issue": ""} for cid in criterion_ids
            ],
            "feedback_supported": True,
            "feedback_issue": "",
        }
    )


def negative_grade_verdict(
    criterion_ids: tuple[str, ...] = ("c1", "c2", "c3", "c4"),
) -> str:
    """Render a scripted verdict rejecting every status."""
    return json.dumps(
        {
            "gradable_supported": True,
            "results": [
                {"id": cid, "supported": False, "issue": "not supported"}
                for cid in criterion_ids
            ],
            "feedback_supported": False,
            "feedback_issue": "not supported",
        }
    )


def answer_reply(
    claims: list[tuple[str, list[tuple[UUID, str]]]], *, answer: str = "An answer."
) -> str:
    """Render one scripted answerable Q&A reply."""
    return json.dumps(
        {
            "answerable": True,
            "answer": answer,
            "claims": [
                {
                    "text": text,
                    "evidence": [
                        {"chunk_id": str(chunk), "quote": quote}
                        for chunk, quote in items
                    ],
                }
                for text, items in claims
            ],
        }
    )


def refusal_reply() -> str:
    """Render one scripted outside-source Q&A reply."""
    return json.dumps({"answerable": False, "answer": "", "claims": []})


def supportive_answer_verdict(count: int) -> str:
    """Render a scripted verdict accepting the answer and every claim."""
    return json.dumps(
        {
            "answer_supported": True,
            "answer_issue": "",
            "claims": [
                {"index": i, "supported": True, "issue": ""} for i in range(count)
            ],
        }
    )


def negative_answer_verdict(count: int) -> str:
    """Render a scripted verdict rejecting the answer and every claim."""
    return json.dumps(
        {
            "answer_supported": False,
            "answer_issue": "not supported",
            "claims": [
                {"index": i, "supported": False, "issue": "not supported"}
                for i in range(count)
            ],
        }
    )


def generation_reply(
    prompt: str, rubric: list[dict], chunk_ids: dict[str, UUID]
) -> str:
    """Render one scripted question-generation reply for the frozen rubric.

    ``rubric`` is cases["grading"]["rubric"]; ``chunk_ids`` maps quote ID to
    the chunk holding it.
    """
    from eval.v1.pages import EXPECTED_QUOTES as quotes

    return json.dumps(
        {
            "rubric_version": "v1",
            "prompt": prompt,
            "criteria": [
                {
                    "id": item["id"],
                    "concept": item["concept"],
                    "weight": item["weight"],
                    "evidence": [
                        {
                            "chunk_id": str(chunk_ids[quote_id]),
                            "quote": quotes[quote_id][1],
                        }
                        for quote_id in item["evidence_quotes"]
                    ],
                }
                for item in rubric
            ],
        }
    )


def supportive_question_verdict(criterion_ids: list[str]) -> str:
    """Render a scripted verdict accepting the question and every criterion."""
    return json.dumps(
        {
            "question_supported": True,
            "question_issue": "",
            "criteria": [
                {"id": cid, "supported": True, "issue": ""} for cid in criterion_ids
            ],
        }
    )


__all__ = [
    "CRITERION_ID",
    "DEVANAGARI",
    "EVAL_DIR",
    "FIXTURE_VERSION",
    "LATIN",
    "LEAK_WORDS",
    "MULTIPLIERS",
    "CaseRecord",
    "ScriptedClient",
    "Timer",
    "answer_reply",
    "expected_score",
    "generation_reply",
    "grade_reply",
    "load_cases",
    "load_manifest",
    "negative_answer_verdict",
    "negative_grade_verdict",
    "pdf_bytes",
    "pdf_sha256",
    "quote_page",
    "refusal_reply",
    "rubric_leak_issues",
    "rubric_weights",
    "supportive_answer_verdict",
    "supportive_grade_verdict",
    "supportive_question_verdict",
    "uses_script",
    "verify_evidence",
    "verify_frozen_scores",
]
