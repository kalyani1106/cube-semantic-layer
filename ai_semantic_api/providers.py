import json
import logging
import os
import re
import time
from abc import ABC, abstractmethod
from typing import Any

import requests
from fastapi import HTTPException
from models import QueryPlan

logger = logging.getLogger(__name__)


def extract_json_from_text(raw_text: str) -> dict[str, Any]:
    """Robust extraction of JSON objects from LLM response text."""
    clean_text = raw_text.strip()

    # Case 1: Markdown code fences
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", clean_text)
    if fence_match:
        clean_text = fence_match.group(1).strip()

    # Case 2: Direct parse
    try:
        return json.loads(clean_text)
    except json.JSONDecodeError:
        pass

    # Case 3: Embedded outermost curly braces
    start = clean_text.find("{")
    end = clean_text.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = clean_text[start : end + 1]
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass

    raise ValueError(f"Invalid JSON response returned by LLM: {raw_text[:200]}")


class BaseAIProvider(ABC):
    """Abstract Base Class for AI query planning providers."""

    @abstractmethod
    def plan_query(self, question: str, system_prompt: str) -> QueryPlan:
        """Translates natural language question and catalog prompt into a structured QueryPlan."""
        pass

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Returns the provider's unique identifier (e.g. 'ollama', 'openai')."""
        pass


class OllamaProvider(BaseAIProvider):
    """Query planner provider using local Ollama instance."""

    def __init__(
        self,
        ollama_url: str = "http://localhost:11434",
        model_name: str = "llama3.2:3b",
        timeout: int = 120,
    ):
        self.ollama_url = ollama_url.rstrip("/")
        self.model_name = model_name
        self.timeout = timeout

    @property
    def provider_name(self) -> str:
        return "ollama"

    def plan_query(self, question: str, system_prompt: str) -> QueryPlan:
        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"User analytical question: {question}"},
            ],
            "stream": False,
            "format": "json",
            "options": {
                "temperature": 0.0,
            },
        }

        try:
            resp = requests.post(
                f"{self.ollama_url}/api/chat",
                json=payload,
                timeout=self.timeout,
            )
        except requests.Timeout as exc:
            logger.error("Ollama timed out after %d seconds: %s", self.timeout, exc)
            raise HTTPException(
                status_code=504,
                detail=f"Ollama query planner timed out after {self.timeout} seconds.",
            ) from exc
        except requests.ConnectionError as exc:
            logger.error("Failed to connect to Ollama at %s: %s", self.ollama_url, exc)
            raise HTTPException(
                status_code=502,
                detail=f"Cannot connect to Ollama at {self.ollama_url}. Ensure the service is running.",
            ) from exc
        except Exception as exc:
            logger.error("Unexpected error connecting to Ollama: %s", exc)
            raise HTTPException(
                status_code=502,
                detail=f"Failed to query Ollama: {exc}",
            ) from exc

        if not resp.ok:
            logger.error("Ollama error (HTTP %d): %s", resp.status_code, resp.text)
            raise HTTPException(
                status_code=502,
                detail=f"Ollama returned HTTP {resp.status_code}: {resp.text}",
            )

        try:
            data = resp.json()
            raw_content = data.get("message", {}).get("content", "")
            if not raw_content and "response" in data:
                raw_content = data["response"]
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to parse Ollama response envelope as JSON: {exc}",
            ) from exc

        try:
            plan_dict = extract_json_from_text(raw_content)
            return QueryPlan(**plan_dict)
        except Exception as exc:
            logger.error("Failed to extract valid QueryPlan from Ollama output: %s", exc)
            raise HTTPException(
                status_code=502,
                detail=f"Ollama returned malformed query plan JSON: {exc}",
            ) from exc


class OpenAIProvider(BaseAIProvider):
    """Query planner provider using OpenAI API with structured output."""

    def __init__(
        self,
        api_key: str | None = None,
        model_name: str = "gpt-4o-mini",
        base_url: str | None = None,
        timeout: int = 60,
    ):
        self.api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY", "")
        self.model_name = model_name
        self.base_url = base_url or os.getenv("OPENAI_BASE_URL", None)
        self.timeout = timeout
        self._client = None

    @property
    def provider_name(self) -> str:
        return "openai"

    def _get_client(self):
        if not self.api_key:
            raise HTTPException(
                status_code=502,
                detail="OpenAI API key is missing. Set OPENAI_API_KEY in environment or .env.",
            )
        if self._client is None:
            try:
                import openai
                self._client = openai.OpenAI(
                    api_key=self.api_key,
                    base_url=self.base_url,
                    timeout=self.timeout,
                )
            except Exception as e:
                raise HTTPException(
                    status_code=502,
                    detail=f"Failed to initialize OpenAI client: {e}",
                ) from e
        return self._client

    def plan_query(self, question: str, system_prompt: str) -> QueryPlan:
        client = self._get_client()

        try:
            import openai
            response = client.chat.completions.create(
                model=self.model_name,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": f"User analytical question: {question}"},
                ],
                temperature=0.0,
                response_format={"type": "json_object"},
            )
            raw_content = response.choices[0].message.content or ""
        except Exception as exc:
            # Map OpenAI exceptions to standard HTTP error codes
            err_name = type(exc).__name__
            logger.error("OpenAI error (%s): %s", err_name, exc)

            if "AuthenticationError" in err_name:
                raise HTTPException(
                    status_code=502,
                    detail="OpenAI authentication failed: Invalid or expired API key.",
                ) from exc
            elif "RateLimitError" in err_name:
                raise HTTPException(
                    status_code=429,
                    detail="OpenAI rate limit exceeded. Please retry later.",
                ) from exc
            elif "APITimeoutError" in err_name:
                raise HTTPException(
                    status_code=504,
                    detail=f"OpenAI request timed out after {self.timeout} seconds.",
                ) from exc
            elif "APIConnectionError" in err_name:
                raise HTTPException(
                    status_code=502,
                    detail="Failed to connect to OpenAI API endpoint.",
                ) from exc
            else:
                raise HTTPException(
                    status_code=502,
                    detail=f"OpenAI request failed: {exc}",
                ) from exc

        try:
            plan_dict = extract_json_from_text(raw_content)
            return QueryPlan(**plan_dict)
        except Exception as exc:
            logger.error("Failed to parse OpenAI response as QueryPlan: %s", exc)
            raise HTTPException(
                status_code=502,
                detail=f"OpenAI returned malformed query plan JSON: {exc}",
            ) from exc


class GeminiProvider(BaseAIProvider):
    """Query planner provider using Google Gemini API free tier with structured output."""

    def __init__(
        self,
        api_key: str | None = None,
        model_name: str = "gemini-3.5-flash-lite",
        timeout: int = 60,
    ):
        self.api_key = api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")
        self.model_name = model_name or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        self.timeout = timeout
        self._client = None

    @property
    def provider_name(self) -> str:
        return "gemini"

    def _get_client(self):
        if not self.api_key:
            raise HTTPException(
                status_code=502,
                detail="Gemini API key is missing. Set GEMINI_API_KEY in environment or .env.",
            )
        if self._client is None:
            try:
                from google import genai
                from google.genai import types
                timeout_ms = min(max(int(self.timeout), 5), 25) * 1000
                self._client = genai.Client(
                    api_key=self.api_key,
                    http_options=types.HttpOptions(timeout=timeout_ms),
                )
            except Exception as e:
                raise HTTPException(
                    status_code=502,
                    detail=f"Failed to initialize Google Gemini client: {e}",
                ) from e
        return self._client

    FREE_TIER_FALLBACK_MODELS = ("gemini-flash-lite-latest", "gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash")

    def plan_query(self, question: str, system_prompt: str) -> QueryPlan:
        from google.genai import types
        from google.genai.errors import ClientError, ServerError

        prompt_content = f"{system_prompt}\n\nUser analytical question: {question}"
        raw_content = ""

        # Build ordered candidate list starting with configured model, then verified free-tier fallbacks
        candidate_models = [self.model_name]
        for fallback in self.FREE_TIER_FALLBACK_MODELS:
            if fallback not in candidate_models:
                candidate_models.append(fallback)

        last_rate_limit_error: Exception | None = None
        last_server_error: Exception | None = None
        last_timeout_error: Exception | None = None
        last_not_found_error: Exception | None = None

        for idx, target_model in enumerate(candidate_models):
            is_last_model = idx == len(candidate_models) - 1
            for attempt in range(2):
                client = self._get_client()
                try:
                    response = client.models.generate_content(
                        model=target_model,
                        contents=prompt_content,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            temperature=0.0,
                        ),
                    )
                    raw_content = response.text or ""
                    last_rate_limit_error = None
                    last_server_error = None
                    last_timeout_error = None
                    last_not_found_error = None
                    break
                except ClientError as exc:
                    err_msg = str(exc)
                    logger.error("Gemini ClientError (%s): %s", type(exc).__name__, exc)
                    if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
                        last_rate_limit_error = exc
                        if not is_last_model:
                            logger.warning(
                                "Gemini free-tier quota/rate limit reached on %s; failing over to next free-tier model...",
                                target_model,
                            )
                            break
                        raise HTTPException(
                            status_code=429,
                            detail="Gemini API rate limit exceeded. Please retry later.",
                        ) from exc
                    elif "404" in err_msg or "NOT_FOUND" in err_msg:
                        last_not_found_error = exc
                        if not is_last_model:
                            logger.warning(
                                "Gemini model '%s' not found/available; failing over to next free-tier model...",
                                target_model,
                            )
                            break
                        raise HTTPException(
                            status_code=502,
                            detail=f"Gemini model '{target_model}' is not available or deprecated on the free tier: {err_msg}",
                        ) from exc
                    elif "400" in err_msg or "403" in err_msg or "API_KEY_INVALID" in err_msg:
                        raise HTTPException(
                            status_code=502,
                            detail=f"Gemini authentication or client error: {err_msg}",
                        ) from exc
                    else:
                        raise HTTPException(
                            status_code=502,
                            detail=f"Gemini API client error: {err_msg}",
                        ) from exc
                except ServerError as exc:
                    last_server_error = exc
                    if attempt == 0:
                        logger.warning(
                            "Gemini ServerError on %s (503 high demand), retrying in 0.8s...",
                            target_model,
                        )
                        time.sleep(0.8)
                        continue
                    if not is_last_model:
                        logger.warning(
                            "Gemini ServerError on %s (503 high demand), failing over to next free-tier model...",
                            target_model,
                        )
                        break
                    break
                except Exception as exc:
                    err_lower = str(exc).lower()
                    if "timeout" in err_lower or "timed out" in err_lower:
                        last_timeout_error = exc
                        logger.warning("Gemini request timed out on %s: %s", target_model, exc)
                        break
                    if attempt == 0 and ("10053" in err_lower or "connection" in err_lower or "aborted" in err_lower):
                        logger.warning("Transient network error (%s), resetting client and retrying...", exc)
                        self._client = None
                        time.sleep(1)
                        continue
                    logger.error("Unexpected Gemini error: %s", exc)
                    raise HTTPException(
                        status_code=502,
                        detail=f"Gemini request failed: {exc}",
                    ) from exc

            if last_rate_limit_error is None and last_server_error is None and last_timeout_error is None and last_not_found_error is None:
                break

        if last_rate_limit_error is not None:
            raise HTTPException(
                status_code=429,
                detail="Gemini API rate limit exceeded. Please retry later.",
            ) from last_rate_limit_error
        if last_server_error is not None:
            logger.error("Gemini ServerError across all free-tier models: %s", last_server_error)
            raise HTTPException(
                status_code=503,
                detail=f"Gemini service is temporarily unavailable or experiencing high demand: {last_server_error}",
            ) from last_server_error
        if last_timeout_error is not None:
            logger.error("Gemini request timed out across all free-tier models: %s", last_timeout_error)
            raise HTTPException(
                status_code=504,
                detail=f"Gemini request timed out across available free-tier models: {last_timeout_error}",
            ) from last_timeout_error

        try:
            plan_dict = extract_json_from_text(raw_content)
            return QueryPlan(**plan_dict)
        except Exception as exc:
            logger.error("Failed to parse Gemini response as QueryPlan: %s", exc)
            raise HTTPException(
                status_code=502,
                detail=f"Gemini returned malformed query plan JSON: {exc}",
            ) from exc


def get_ai_provider(
    provider_name: str | None = None,
    gemini_key: str | None = None,
    gemini_model: str | None = None,
    openai_key: str | None = None,
    openai_model: str | None = None,
    ollama_url: str | None = None,
    ollama_model: str | None = None,
) -> BaseAIProvider:
    """Factory to instantiate the selected AI provider based on configuration."""
    provider_type = (provider_name or os.getenv("AI_PROVIDER", "gemini")).strip().lower()

    if provider_type == "gemini":
        return GeminiProvider(
            api_key=gemini_key or os.getenv("GEMINI_API_KEY", ""),
            model_name=gemini_model or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        )
    elif provider_type == "openai":
        return OpenAIProvider(
            api_key=openai_key or os.getenv("OPENAI_API_KEY", ""),
            model_name=openai_model or os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        )
    elif provider_type == "ollama":
        return OllamaProvider(
            ollama_url=ollama_url or os.getenv("OLLAMA_URL", "http://localhost:11434"),
            model_name=ollama_model or os.getenv("OLLAMA_MODEL", "llama3.2:3b"),
        )
    else:
        raise ValueError(f"Unsupported AI_PROVIDER '{provider_type}'. Supported: 'gemini', 'openai', 'ollama'.")
