import json
from unittest.mock import MagicMock, patch
import pytest
from fastapi import HTTPException

from providers import (
    GeminiProvider,
    OllamaProvider,
    OpenAIProvider,
    extract_json_from_text,
    get_ai_provider,
)
from models import QueryPlan


def test_extract_json_from_text_variants():
    # Direct
    assert extract_json_from_text('{"status": "ready"}') == {"status": "ready"}

    # Fenced
    assert extract_json_from_text('```json\n{"status": "ready"}\n```') == {"status": "ready"}

    # Surrounding prose
    assert extract_json_from_text('Here is the plan:\n{"status": "ready"}\nDone.') == {"status": "ready"}

    # Malformed
    with pytest.raises(ValueError):
        extract_json_from_text("no json here")


@patch("requests.post")
def test_ollama_provider_success(mock_post):
    mock_resp = MagicMock()
    mock_resp.ok = True
    mock_resp.json.return_value = {
        "message": {"content": json.dumps({"status": "ready", "measures": ["orders.total_revenue"]})}
    }
    mock_post.return_value = mock_resp

    provider = OllamaProvider(ollama_url="http://mock:11434")
    plan = provider.plan_query("total revenue", "catalog prompt")
    assert plan.status == "ready"
    assert plan.measures == ["orders.total_revenue"]
    assert provider.provider_name == "ollama"


@patch("requests.post")
def test_ollama_provider_timeout_raises_504(mock_post):
    import requests
    mock_post.side_effect = requests.Timeout("Connection timed out")

    provider = OllamaProvider(timeout=5)
    with pytest.raises(HTTPException) as exc:
        provider.plan_query("question", "prompt")
    assert exc.value.status_code == 504
    assert "timed out" in exc.value.detail.lower()


@patch("requests.post")
def test_ollama_provider_connection_error_raises_502(mock_post):
    import requests
    mock_post.side_effect = requests.ConnectionError("Refused")

    provider = OllamaProvider()
    with pytest.raises(HTTPException) as exc:
        provider.plan_query("question", "prompt")
    assert exc.value.status_code == 502
    assert "cannot connect" in exc.value.detail.lower()


def test_openai_provider_missing_key_raises_502():
    provider = OpenAIProvider(api_key="")
    with pytest.raises(HTTPException) as exc:
        provider.plan_query("question", "prompt")
    assert exc.value.status_code == 502
    assert "api key is missing" in exc.value.detail.lower()


@patch("openai.OpenAI")
def test_openai_provider_success(mock_openai_cls):
    mock_client = MagicMock()
    mock_openai_cls.return_value = mock_client

    mock_choice = MagicMock()
    mock_choice.message.content = json.dumps({
        "status": "ready",
        "intent": "Customer counts by city",
        "measures": ["customers.count"],
        "dimensions": ["customers.city"]
    })
    mock_response = MagicMock()
    mock_response.choices = [mock_choice]
    mock_client.chat.completions.create.return_value = mock_response

    provider = OpenAIProvider(api_key="sk-test-key-12345")
    plan = provider.plan_query("How many customers per city?", "system prompt")

    assert plan.status == "ready"
    assert plan.measures == ["customers.count"]
    assert plan.dimensions == ["customers.city"]
    assert provider.provider_name == "openai"


@patch("openai.OpenAI")
def test_openai_provider_auth_error_raises_502(mock_openai_cls):
    import openai
    mock_client = MagicMock()
    mock_openai_cls.return_value = mock_client
    mock_client.chat.completions.create.side_effect = openai.AuthenticationError(
        message="Incorrect API key provided",
        response=MagicMock(status_code=401),
        body={}
    )

    provider = OpenAIProvider(api_key="sk-invalid-key")
    with pytest.raises(HTTPException) as exc:
        provider.plan_query("question", "prompt")
    assert exc.value.status_code == 502
    assert "authentication failed" in exc.value.detail.lower()


@patch("openai.OpenAI")
def test_openai_provider_rate_limit_raises_429(mock_openai_cls):
    import openai
    mock_client = MagicMock()
    mock_openai_cls.return_value = mock_client
    mock_client.chat.completions.create.side_effect = openai.RateLimitError(
        message="Rate limit reached",
        response=MagicMock(status_code=429),
        body={}
    )

    provider = OpenAIProvider(api_key="sk-test-key")
    with pytest.raises(HTTPException) as exc:
        provider.plan_query("question", "prompt")
    assert exc.value.status_code == 429
    assert "rate limit" in exc.value.detail.lower()


@patch("openai.OpenAI")
def test_openai_provider_timeout_raises_504(mock_openai_cls):
    import openai
    mock_client = MagicMock()
    mock_openai_cls.return_value = mock_client
    mock_client.chat.completions.create.side_effect = openai.APITimeoutError(
        request=MagicMock()
    )

    provider = OpenAIProvider(api_key="sk-test-key")
    with pytest.raises(HTTPException) as exc:
        provider.plan_query("question", "prompt")
    assert exc.value.status_code == 504
    assert "timed out" in exc.value.detail.lower()


def test_gemini_provider_missing_key_raises_502():
    provider = GeminiProvider(api_key="")
    with pytest.raises(HTTPException) as exc:
        provider.plan_query("question", "prompt")
    assert exc.value.status_code == 502
    assert "api key is missing" in exc.value.detail.lower()


@patch("google.genai.Client")
def test_gemini_provider_success(mock_client_cls):
    mock_client = MagicMock()
    mock_client_cls.return_value = mock_client

    mock_resp = MagicMock()
    mock_resp.text = json.dumps({
        "status": "ready",
        "intent": "Total orders placed",
        "measures": ["orders.total_orders"],
        "dimensions": []
    })
    mock_client.models.generate_content.return_value = mock_resp

    provider = GeminiProvider(api_key="gemini-fake-key", model_name="gemini-flash-latest")
    plan = provider.plan_query("How many orders were placed?", "prompt")
    assert plan.status == "ready"
    assert plan.measures == ["orders.total_orders"]
    assert provider.provider_name == "gemini"


@patch("google.genai.Client")
def test_gemini_provider_rate_limit_raises_429(mock_client_cls):
    from google.genai.errors import ClientError
    mock_client = MagicMock()
    mock_client_cls.return_value = mock_client
    mock_client.models.generate_content.side_effect = ClientError(429, {"error": {"message": "RESOURCE_EXHAUSTED"}})

    provider = GeminiProvider(api_key="gemini-fake-key")
    with pytest.raises(HTTPException) as exc:
        provider.plan_query("question", "prompt")
    assert exc.value.status_code == 429
    assert "rate limit" in exc.value.detail.lower()


@patch("google.genai.Client")
def test_gemini_provider_model_not_found_raises_502(mock_client_cls):
    from google.genai.errors import ClientError
    mock_client = MagicMock()
    mock_client_cls.return_value = mock_client
    mock_client.models.generate_content.side_effect = ClientError(404, {"error": {"message": "NOT_FOUND model deprecated"}})

    provider = GeminiProvider(api_key="gemini-fake-key", model_name="deprecated-model")
    with pytest.raises(HTTPException) as exc:
        provider.plan_query("question", "prompt")
    assert exc.value.status_code == 502
    assert "not available or deprecated" in exc.value.detail.lower()


@patch("providers.time.sleep")
@patch("google.genai.Client")
def test_gemini_provider_server_error_raises_503(mock_client_cls, _mock_sleep):
    from google.genai.errors import ServerError
    mock_client = MagicMock()
    mock_client_cls.return_value = mock_client
    mock_client.models.generate_content.side_effect = ServerError(503, {"error": {"message": "UNAVAILABLE"}})

    provider = GeminiProvider(api_key="gemini-fake-key")
    with pytest.raises(HTTPException) as exc:
        provider.plan_query("question", "prompt")
    assert exc.value.status_code == 503
    assert "temporarily unavailable" in exc.value.detail.lower()


@patch("providers.time.sleep")
@patch("google.genai.Client")
def test_gemini_provider_503_falls_back_to_free_tier_lite(mock_client_cls, _mock_sleep):
    from google.genai.errors import ServerError
    mock_client = MagicMock()
    mock_client_cls.return_value = mock_client

    ok_resp = MagicMock()
    ok_resp.text = json.dumps({
        "status": "ready",
        "intent": "Total orders",
        "explanation": "Counts orders",
        "measures": ["orders.total_orders"],
        "dimensions": [],
    })

    def side_effect(*, model, contents, config):
        if model == "gemini-flash-latest":
            raise ServerError(503, {"error": {"message": "UNAVAILABLE"}})
        if model == "gemini-flash-lite-latest":
            return ok_resp
        raise AssertionError(f"Unexpected model: {model}")

    mock_client.models.generate_content.side_effect = side_effect

    provider = GeminiProvider(api_key="gemini-fake-key", model_name="gemini-flash-latest")
    plan = provider.plan_query("How many orders?", "prompt")
    assert plan.status == "ready"
    assert plan.measures == ["orders.total_orders"]


@patch("providers.time.sleep")
@patch("google.genai.Client")
def test_gemini_provider_429_falls_back_to_free_tier_lite(mock_client_cls, _mock_sleep):
    from google.genai.errors import ClientError
    mock_client = MagicMock()
    mock_client_cls.return_value = mock_client

    ok_resp = MagicMock()
    ok_resp.text = json.dumps({
        "status": "ready",
        "intent": "Total orders",
        "explanation": "Counts orders",
        "measures": ["orders.total_orders"],
        "dimensions": [],
    })

    def side_effect(*, model, contents, config):
        if model == "gemini-flash-latest":
            raise ClientError(429, {"error": {"message": "RESOURCE_EXHAUSTED"}})
        if model == "gemini-flash-lite-latest":
            return ok_resp
        raise AssertionError(f"Unexpected model: {model}")

    mock_client.models.generate_content.side_effect = side_effect

    provider = GeminiProvider(api_key="gemini-fake-key", model_name="gemini-flash-latest")
    plan = provider.plan_query("How many orders?", "prompt")
    assert plan.status == "ready"
    assert plan.measures == ["orders.total_orders"]


def test_get_ai_provider_factory():
    p_default = get_ai_provider(gemini_key="gemini-fake")
    assert isinstance(p_default, GeminiProvider)
    assert p_default.provider_name == "gemini"

    p_gemini = get_ai_provider("gemini", gemini_key="gemini-fake")
    assert isinstance(p_gemini, GeminiProvider)
    assert p_gemini.provider_name == "gemini"

    p1 = get_ai_provider("ollama")
    assert isinstance(p1, OllamaProvider)
    assert p1.provider_name == "ollama"

    p2 = get_ai_provider("openai", openai_key="sk-fake")
    assert isinstance(p2, OpenAIProvider)
    assert p2.provider_name == "openai"

    with pytest.raises(ValueError):
        get_ai_provider("unsupported_ai")

