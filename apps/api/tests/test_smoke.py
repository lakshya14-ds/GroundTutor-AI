import httpx
import pytest

from app import smoke


def test_spark_accepts_structured_assistant_content(monkeypatch):
    monkeypatch.setenv("META_API_KEY", "test-key")

    def post(url, **kwargs):
        assert url == smoke.META_ENDPOINT
        assert kwargs["json"]["model"] == smoke.DEFAULT_MODEL
        assert kwargs["json"]["response_format"]["type"] == "json_schema"
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"finish_reason": "stop", "message": {"content": '{"answer":"Paris"}'}}]},
        )

    monkeypatch.delenv("META_SPARK_MODEL", raising=False)
    monkeypatch.setattr(smoke.httpx, "post", post)
    assert "schema-valid JSON" in smoke.check_spark()


def test_spark_rejects_non_schema_content():
    with pytest.raises(ValueError):
        smoke.SparkCheck.model_validate_json('{"answer":"Paris","extra":true}')
