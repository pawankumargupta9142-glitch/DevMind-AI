from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
import json
import re
from typing import Any, Protocol

import httpx


class AIServiceError(Exception):
    """Base error for configured AI provider failures."""


class AIConfigurationError(AIServiceError):
    pass


class AIProviderTimeoutError(AIServiceError):
    pass


class AIRateLimitError(AIServiceError):
    pass


class AIProviderUnavailableError(AIServiceError):
    pass


class AIProviderResponseError(AIServiceError):
    pass


class AIProviderPayloadTooLargeError(AIProviderResponseError):
    pass


class AIProviderIncompleteResponseError(AIProviderResponseError):
    pass


_UNSUPPORTED_GROQ_SCHEMA_KEYWORDS = {
    "exclusiveMaximum",
    "exclusiveMinimum",
    "format",
    "maxItems",
    "maxLength",
    "maxProperties",
    "maximum",
    "minItems",
    "minLength",
    "minProperties",
    "minimum",
    "multipleOf",
    "pattern",
    "uniqueItems",
}


def groq_strict_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    definitions = schema.get("$defs", {})

    def normalize(node: Any, resolving: frozenset[str] = frozenset()) -> Any:
        if isinstance(node, list):
            return [normalize(item, resolving) for item in node]
        if not isinstance(node, dict):
            return node

        reference = node.get("$ref")
        if isinstance(reference, str) and reference.startswith("#/$defs/"):
            definition_name = reference.removeprefix("#/$defs/")
            if definition_name in resolving or definition_name not in definitions:
                raise ValueError("Unsupported recursive JSON schema")
            resolved = deepcopy(definitions[definition_name])
            resolved.update(
                {key: value for key, value in node.items() if key != "$ref"}
            )
            return normalize(resolved, resolving | {definition_name})

        result = {
            key: normalize(value, resolving)
            for key, value in node.items()
            if key not in {"$defs", "default"}
            and key not in _UNSUPPORTED_GROQ_SCHEMA_KEYWORDS
        }
        properties = result.get("properties")
        if result.get("type") == "object" and isinstance(properties, dict):
            result["required"] = list(properties)
            result["additionalProperties"] = False
        return result

    strict_schema = normalize(schema)
    if not isinstance(strict_schema, dict):
        raise ValueError("Structured output schema must be an object")
    return strict_schema


def _safe_provider_error_message(response: httpx.Response, api_key: str) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"The AI provider returned HTTP {response.status_code}"
    if not isinstance(body, dict) or not isinstance(body.get("error"), dict):
        return f"The AI provider returned HTTP {response.status_code}"

    message = body["error"].get("message")
    if not isinstance(message, str) or not message.strip():
        return f"The AI provider returned HTTP {response.status_code}"

    message = re.sub(r"[\x00-\x1f\x7f]+", " ", message).strip()
    if api_key:
        message = message.replace(api_key, "[redacted]")
    message = re.sub(
        r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+",
        "Bearer [redacted]",
        message,
    )
    message = re.sub(
        r"(?i)\b(?:gsk_[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9_-]{8,}|"
        r"gh[pousr]_[A-Za-z0-9_]{8,}|github_pat_[A-Za-z0-9_]{8,})\b",
        "[redacted]",
        message,
    )
    message = re.sub(
        r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|"
        r"client[_-]?secret|jwt[_-]?secret|secret[_-]?key|password|"
        r"authorization)\s*[:=]\s*"
        r"""["']?[^,\s"'<>]+""",
        r"\1=[redacted]",
        message,
    )
    message = re.sub(
        r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\."
        r"[A-Za-z0-9_-]{8,}\b",
        "[redacted]",
        message,
    )
    message = message[:300]
    return (
        f"The AI provider returned HTTP {response.status_code}: {message}"
        if message
        else f"The AI provider returned HTTP {response.status_code}"
    )


class MessageLike(Protocol):
    role: str
    content: str


@dataclass(frozen=True)
class AISettings:
    provider: str | None
    api_key: str | None
    base_url: str
    model: str | None
    timeout_seconds: float


class AIService:
    def __init__(
        self,
        settings: AISettings,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._client = client

    def request_size_bytes(
        self,
        messages: Sequence[MessageLike | Mapping[str, str]],
        *,
        response_format: Mapping[str, object] | None = None,
        max_completion_tokens: int | None = None,
    ) -> int:
        model = self._settings.model
        if not model:
            raise AIConfigurationError(
                "AI is not configured. Set AI_PROVIDER, AI_API_KEY, and AI_MODEL."
            )
        return len(
            self._encode_payload(
                model,
                messages,
                response_format=response_format,
                max_completion_tokens=max_completion_tokens,
            )
        )

    async def complete(
        self,
        messages: Sequence[MessageLike | Mapping[str, str]],
        *,
        max_request_bytes: int | None = None,
        response_format: Mapping[str, object] | None = None,
        max_completion_tokens: int | None = None,
    ) -> str:
        settings = self._settings
        if (
            settings.provider != "openai_compatible"
            or not settings.api_key
            or not settings.model
        ):
            raise AIConfigurationError(
                "AI is not configured. Set AI_PROVIDER, AI_API_KEY, and AI_MODEL."
            )

        request_body = self._encode_payload(
            settings.model,
            messages,
            response_format=response_format,
            max_completion_tokens=max_completion_tokens,
        )
        if max_request_bytes is not None and len(request_body) > max_request_bytes:
            raise AIProviderPayloadTooLargeError(
                "The serialized AI request exceeds the configured size limit"
            )
        headers = {"Authorization": f"Bearer {settings.api_key}"}
        try:
            if self._client is not None:
                response = await self._client.post(
                    f"{settings.base_url}/chat/completions",
                    content=request_body,
                    headers={**headers, "Content-Type": "application/json"},
                    timeout=settings.timeout_seconds,
                )
            else:
                async with httpx.AsyncClient(
                    timeout=settings.timeout_seconds
                ) as client:
                    response = await client.post(
                        f"{settings.base_url}/chat/completions",
                        content=request_body,
                        headers={**headers, "Content-Type": "application/json"},
                    )
        except httpx.TimeoutException as exc:
            raise AIProviderTimeoutError("The AI provider timed out") from exc
        except httpx.RequestError as exc:
            raise AIProviderUnavailableError(
                "The AI provider could not be reached"
            ) from exc

        if response.status_code == 429:
            raise AIRateLimitError("The AI provider rate limit was reached")
        if response.status_code in {401, 403}:
            raise AIConfigurationError(
                "The AI provider rejected its configured credentials"
            )
        if response.status_code == 413:
            raise AIProviderPayloadTooLargeError(
                "The AI provider rejected the request because it was too large"
            )
        if response.status_code >= 500:
            raise AIProviderUnavailableError("The AI provider is unavailable")
        if response.is_error:
            raise AIProviderResponseError(
                _safe_provider_error_message(response, settings.api_key)
            )

        try:
            choice = response.json()["choices"][0]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise AIProviderResponseError(
                "The AI provider returned an invalid response"
            ) from exc
        if not isinstance(choice, dict):
            raise AIProviderResponseError(
                "The AI provider returned an invalid response"
            )
        if choice.get("finish_reason") == "length":
            raise AIProviderIncompleteResponseError(
                "The AI provider response was incomplete because it reached the "
                "completion token limit"
            )
        try:
            content = choice["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise AIProviderResponseError(
                "The AI provider returned an invalid response"
            ) from exc
        if not isinstance(content, str) or not content.strip():
            raise AIProviderResponseError(
                "The AI provider returned an empty response"
            )
        return content.strip()

    @staticmethod
    def _encode_payload(
        model: str,
        messages: Sequence[MessageLike | Mapping[str, str]],
        *,
        response_format: Mapping[str, object] | None = None,
        max_completion_tokens: int | None = None,
    ) -> bytes:
        payload = {
            "model": model,
            "messages": [
                {
                    "role": (
                        message["role"]
                        if isinstance(message, Mapping)
                        else message.role
                    ),
                    "content": (
                        message["content"]
                        if isinstance(message, Mapping)
                        else message.content
                    ),
                }
                for message in messages
            ],
        }
        if response_format is not None:
            payload["response_format"] = response_format
        if max_completion_tokens is not None:
            payload["max_completion_tokens"] = max_completion_tokens
        return json.dumps(
            payload,
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("utf-8")
