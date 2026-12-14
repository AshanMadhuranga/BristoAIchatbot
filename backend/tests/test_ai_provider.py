"""OpenAI wire-contract tests: synthetic bodies and MockTransport, never live API calls."""

import json
from unittest.mock import Mock

import httpx
import pytest

from app.core.config import Settings
from app.integrations.ai import AIProviderError, ContextMessage, Understanding
from app.integrations.openai_ai import OpenAIEmbeddingProvider, OpenAIProvider
from app.models.vector import DIMENSIONS, validate_vector


def config():
    return Settings(
        _env_file=None,
        ai_openai_enabled=True,
        openai_api_key="synthetic-key",
        openai_model="test-model",
        openai_embedding_model="test-embedding",
        ai_max_attempts=2,
        ai_timeout_seconds=3,
    )


def understanding():
    return Understanding(
        language="si-Latn",
        confidence=0.92,
        explicit_language=None,
        intent="product_information",
    )


def response(value=None):
    return {
        "status": "completed",
        "output": [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": (value or understanding()).model_dump_json(),
                    }
                ],
            }
        ],
        "usage": {"input_tokens": 42, "output_tokens": 15},
    }


def test_openai_structured_request_and_usage():
    def handler(request):
        assert str(request.url) == "https://api.openai.com/v1/responses"
        assert request.headers["authorization"] == "Bearer synthetic-key"
        data = json.loads(request.content)
        assert data["store"] is False and "tools" not in data
        assert data["text"]["format"]["strict"] is True
        assert "keyword" in data["instructions"]
        assert "me pan eka" in data["input"][0]["content"]
        assert request.extensions["timeout"]["read"] == 3
        return httpx.Response(200, json=response())

    provider = OpenAIProvider(config(), httpx.MockTransport(handler))
    result = provider.analyze([ContextMessage("user", "me pan eka gana kiyanna")], None)
    assert result.value.language == "si-Latn"
    assert result.usage.input_tokens == 42 and result.usage.output_tokens == 15


@pytest.mark.parametrize(
    "status,code,calls",
    [
        (401, "authentication", 1),
        (403, "authentication", 1),
        (400, "request_rejected", 1),
        (429, "rate_limited", 2),
        (503, "unavailable", 2),
    ],
)
def test_structured_api_errors_are_sanitized(status, code, calls):
    handler = Mock(
        return_value=httpx.Response(
            status, json={"error": {"message": "secret customer text"}}
        )
    )
    sleep = Mock()
    provider = OpenAIProvider(config(), httpx.MockTransport(handler), sleep)
    with pytest.raises(AIProviderError) as captured:
        provider.analyze([ContextMessage("user", "test")], None)
    assert str(captured.value) == code
    assert handler.call_count == calls
    assert sleep.call_count == calls - 1


def test_timeout_retry_bound():
    handler = Mock(side_effect=httpx.ReadTimeout("sensitive"))
    provider = OpenAIProvider(
        config(), httpx.MockTransport(handler), lambda delay: None
    )
    with pytest.raises(AIProviderError, match="^timeout$"):
        provider.analyze([ContextMessage("user", "test")], None)
    assert handler.call_count == 2


def test_transient_error_then_success():
    handler = Mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json=response())]
    )
    provider = OpenAIProvider(
        config(), httpx.MockTransport(handler), lambda delay: None
    )
    assert (
        provider.analyze([ContextMessage("user", "test")], None).value
        == understanding()
    )
    assert handler.call_count == 2


@pytest.mark.parametrize(
    "data,code",
    [
        ({"status": "incomplete"}, "incomplete_response"),
        (
            {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "refusal", "refusal": "private"}],
                    }
                ],
            },
            "refusal",
        ),
        ({"status": "completed", "output": []}, "invalid_response"),
        (
            {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "{}"}],
                    }
                ],
            },
            "invalid_response",
        ),
    ],
)
def test_invalid_or_refused_response(data, code):
    provider = OpenAIProvider(
        config(), httpx.MockTransport(lambda request: httpx.Response(200, json=data))
    )
    with pytest.raises(AIProviderError, match=f"^{code}$"):
        provider.analyze([ContextMessage("user", "test")], None)


def test_live_adapter_is_disabled_without_explicit_gate():
    settings = config()
    settings.ai_openai_enabled = False
    handler = Mock()
    with pytest.raises(AIProviderError, match="configuration"):
        OpenAIProvider(settings, httpx.MockTransport(handler)).analyze([], None)
    handler.assert_not_called()


def test_embedding_contract():
    vector = [1.0] + [0.0] * (DIMENSIONS - 1)

    def handler(request):
        assert request.url.path == "/v1/embeddings"
        assert json.loads(request.content)["dimensions"] == DIMENSIONS
        return httpx.Response(
            200, json={"data": [{"embedding": vector}], "usage": {"prompt_tokens": 7}}
        )

    result = OpenAIEmbeddingProvider(config(), httpx.MockTransport(handler)).embed(
        "FICTIONAL sample"
    )
    assert result.value == vector and result.usage.input_tokens == 7


@pytest.mark.parametrize(
    "vector",
    [[1.0], [0.0] * DIMENSIONS, [float("nan")] * DIMENSIONS, [True] * DIMENSIONS],
)
def test_embedding_validation(vector):
    with pytest.raises(ValueError):
        validate_vector(vector)
