"""Opt-in live Spark topic smoke on synthetic material (needs META_API_KEY).

Extracts grounded topics from three synthetic paragraphs and prints titles
with evidence locators (not full quotes). Skips cleanly when credentials are
absent. Run from the repo root::

    uv run --directory apps/api python -m scripts.check_topics
"""

import os
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

from app.smoke import DEFAULT_MODEL
from app.topics import MetaSparkClient, TopicContext, extract_topics

MATERIAL = [
    ("page 1", "Photosynthesis converts light into chemical energy in chloroplasts."),
    ("page 2", "Mitochondria produce ATP through cellular respiration."),
    ("page 3", "The water cycle moves moisture by evaporation and rain."),
]


def main() -> None:
    load_dotenv(Path(__file__).resolve().parents[3] / ".env", encoding="utf-8-sig")
    api_key = os.environ.get("META_API_KEY", "")
    if not api_key:
        print("SKIP: META_API_KEY is not set; live topic smoke unavailable.")
        return
    model = os.environ.get("META_SPARK_MODEL", DEFAULT_MODEL)
    contexts = [
        TopicContext(chunk_id=uuid4(), locator=locator, content=text)
        for locator, text in MATERIAL
    ]
    topics = extract_topics(contexts, client=MetaSparkClient(api_key=api_key, model=model))
    assert 1 <= len(topics) <= 8, f"expected 1-8 topics, got {len(topics)}"
    known = {context.chunk_id for context in contexts}
    for topic in topics:
        assert topic.evidence, "topic without evidence"
        for chunk_id, quote in topic.evidence:
            assert chunk_id in known, "evidence outside supplied material"
    print(f"model: {model}; topics: {len(topics)}")
    for topic in topics:
        print(f"- {topic.title} ({len(topic.evidence)} evidence)")
    print("PASS: live Spark topics grounded to supplied chunks only.")


if __name__ == "__main__":
    main()
