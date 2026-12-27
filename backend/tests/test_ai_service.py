import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from app.services.ai_service import (
    AIConfigurationError,
    AIProviderIncompleteResponseError,
    AIProviderPayloadTooLargeError,
    AIProviderResponseError,
    AIProviderTimeoutError,
    AIRateLimitError,
    AIService,
    AISettings,
    groq_strict_json_schema,
)
from app.schemas.code_fix import CodeFixResult
from app.services.repository_analyzer import RepositoryAnalyzer


def _analysis_response() -> dict[str, object]:
    return {
        "project_summary": "A reviewed project.",
        "technologies": ["Python"],
        "bugs": [],
        "security_issues": [],
        "performance_issues": [],
        "code_quality": [],
        "recommendations": [],
        "overall_score": 85,
    }


def _run_analyzer_with_mocked_provider(
    content: str,
    *,
    finish_reason: str = "stop",
) -> tuple[object, list[dict[str, object]]]:
    requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": finish_reason,
                        "message": {"content": content},
                    }
                ]
            },
        )

    async def run() -> object:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
        ) as client:
            ai_service = AIService(
                AISettings(
                    provider="openai_compatible",
                    api_key="test-secret",
                    base_url="https://api.groq.com/openai/v1",
                    model="openai/gpt-oss-120b",
                    timeout_seconds=5,
                ),
                client=client,
            )
            analyzer = RepositoryAnalyzer(ai_service)
            return await analyzer.analyze(
                repository_id="cf5b5878-828e-42b3-adb7-82b27b7a7761",
                repository_name="octocat/sample",
                description=None,
                default_branch="main",
                structure=["README.md", "src/main.py"],
                files=[{"path": "README.md", "content": "# Sample"}],
                omitted_files=[],
            )

    return asyncio.run(run()), requests


def test_missing_provider_configuration_returns_explicit_error() -> None:
    service = AIService(
        AISettings(
            provider=None,
            api_key=None,
            base_url="https://provider.example/v1",
            model=None,
            timeout_seconds=1,
        )
    )

    with pytest.raises(AIConfigurationError, match="AI is not configured"):
        asyncio.run(service.complete([]))


def test_provider_request_uses_configured_model_and_secret() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Here is the answer."}}]},
        )

    async def run() -> str:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
        ) as client:
            service = AIService(
                AISettings(
                    provider="openai_compatible",
                    api_key="test-secret",
                    base_url="https://provider.example/v1",
                    model="test-model",
                    timeout_seconds=5,
                ),
                client=client,
            )
            return await service.complete(
                [{"role": "user", "content": "Explain this."}]
            )

    assert asyncio.run(run()) == "Here is the answer."
    assert requests[0].url == "https://provider.example/v1/chat/completions"
    assert requests[0].headers["authorization"] == "Bearer test-secret"
    assert requests[0].read()


def test_provider_rate_limit_is_classified_without_returning_body() -> None:
    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(429, json={"error": "secret provider detail"})
            ),
        ) as client:
            service = AIService(
                AISettings(
                    provider="openai_compatible",
                    api_key="test-secret",
                    base_url="https://provider.example/v1",
                    model="test-model",
                    timeout_seconds=5,
                ),
                client=client,
            )
            with pytest.raises(AIRateLimitError) as error:
                await service.complete([])
            assert "secret provider detail" not in str(error.value)

    asyncio.run(run())


def test_provider_timeout_is_classified() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("private timeout detail")

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
        ) as client:
            service = AIService(
                AISettings(
                    provider="openai_compatible",
                    api_key="test-secret",
                    base_url="https://provider.example/v1",
                    model="test-model",
                    timeout_seconds=1,
                ),
                client=client,
            )
            with pytest.raises(AIProviderTimeoutError) as error:
                await service.complete([])
            assert "private timeout detail" not in str(error.value)

    asyncio.run(run())


def test_provider_rejects_oversized_serialized_request_before_sending() -> None:
    requests: list[httpx.Request] = []

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: (
                    requests.append(request)
                    or httpx.Response(
                        200,
                        json={
                            "choices": [
                                {"message": {"content": "unexpected response"}}
                            ]
                        },
                    )
                )
            ),
        ) as client:
            service = AIService(
                AISettings(
                    provider="openai_compatible",
                    api_key="test-secret",
                    base_url="https://provider.example/v1",
                    model="test-model",
                    timeout_seconds=5,
                ),
                client=client,
            )
            with pytest.raises(AIProviderPayloadTooLargeError):
                await service.complete(
                    [{"role": "user", "content": "large request " * 500}],
                    max_request_bytes=1024,
                )

    asyncio.run(run())
    assert requests == []


def test_provider_http_413_is_classified_without_leaking_body() -> None:
    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    413,
                    json={"error": "provider body may include private detail"},
                )
            ),
        ) as client:
            service = AIService(
                AISettings(
                    provider="openai_compatible",
                    api_key="test-secret",
                    base_url="https://provider.example/v1",
                    model="test-model",
                    timeout_seconds=5,
                ),
                client=client,
            )
            with pytest.raises(AIProviderPayloadTooLargeError) as error:
                await service.complete(
                    [{"role": "user", "content": "short prompt"}]
                )
            assert "private detail" not in str(error.value)

    asyncio.run(run())


def test_provider_sends_strict_structured_output_options() -> None:
    request_payloads: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request_payloads.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": '{"ok":true}'},
                    }
                ]
            },
        )

    async def run() -> str:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
        ) as client:
            service = AIService(
                AISettings(
                    provider="openai_compatible",
                    api_key="test-secret",
                    base_url="https://api.groq.com/openai/v1",
                    model="openai/gpt-oss-120b",
                    timeout_seconds=5,
                ),
                client=client,
            )
            return await service.complete(
                [{"role": "user", "content": "Return structured data."}],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "repository_analysis",
                        "strict": True,
                        "schema": {"type": "object"},
                    },
                },
                max_completion_tokens=4096,
                max_request_bytes=4096,
            )

    assert asyncio.run(run()) == '{"ok":true}'
    assert request_payloads[0]["model"] == "openai/gpt-oss-120b"
    assert request_payloads[0]["max_completion_tokens"] == 4096
    assert request_payloads[0]["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "repository_analysis",
            "strict": True,
            "schema": {"type": "object"},
        },
    }


def test_provider_length_finish_reason_is_incomplete() -> None:
    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "finish_reason": "length",
                                "message": {"content": '{"partial":'},
                            }
                        ]
                    },
                )
            ),
        ) as client:
            service = AIService(
                AISettings(
                    provider="openai_compatible",
                    api_key="test-secret",
                    base_url="https://api.groq.com/openai/v1",
                    model="openai/gpt-oss-120b",
                    timeout_seconds=5,
                ),
                client=client,
            )
            with pytest.raises(AIProviderIncompleteResponseError) as error:
                await service.complete([{"role": "user", "content": "Analyze"}])
            assert "incomplete" in str(error.value)
            assert "token limit" in str(error.value)

    asyncio.run(run())


def test_provider_api_error_includes_safe_diagnostic_and_redacts_credentials() -> None:
    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(
                    400,
                    json={
                        "error": {
                            "message": (
                                "Invalid schema: maxLength is unsupported; "
                                "api_key=test-secret; Bearer ghs-access-secret; "
                                "jwt_secret=jwt-private-secret"
                            )
                        }
                    },
                )
            ),
        ) as client:
            service = AIService(
                AISettings(
                    provider="openai_compatible",
                    api_key="test-secret",
                    base_url="https://api.groq.com/openai/v1",
                    model="openai/gpt-oss-120b",
                    timeout_seconds=5,
                ),
                client=client,
            )
            with pytest.raises(AIProviderResponseError) as error:
                await service.complete([{"role": "user", "content": "Analyze"}])
            diagnostic = str(error.value)
            assert diagnostic.startswith("The AI provider returned HTTP 400:")
            assert "maxLength is unsupported" in diagnostic
            assert "test-secret" not in diagnostic
            assert "ghs-access-secret" not in diagnostic
            assert "jwt-private-secret" not in diagnostic
            assert "[redacted]" in diagnostic

    asyncio.run(run())


def test_groq_schema_omits_unsupported_constraints_but_pydantic_keeps_validation():
    schema = groq_strict_json_schema(CodeFixResult.model_json_schema())

    assert "minLength" not in json.dumps(schema)
    assert "maxLength" not in json.dumps(schema)
    assert schema["required"] == ["suggested_code", "explanation"]
    assert schema["additionalProperties"] is False

    with pytest.raises(ValidationError):
        CodeFixResult.model_validate(
            {"suggested_code": "", "explanation": "A valid explanation."}
        )


def test_analyzer_accepts_valid_structured_http_response() -> None:
    result, requests = _run_analyzer_with_mocked_provider(
        json.dumps(_analysis_response())
    )

    assert result.project_summary == "A reviewed project."
    assert result.overall_score == 85
    assert len(requests) == 1
    assert requests[0]["response_format"]["type"] == "json_schema"
    assert requests[0]["response_format"]["json_schema"]["strict"] is True


@pytest.mark.parametrize(
    "response_body",
    [
        {"project_summary": "Missing required fields."},
        {
            **_analysis_response(),
            "bugs": [
                {
                    "title": "Bad severity",
                    "severity": "urgent",
                    "description": "Invalid enum value.",
                    "file_path": None,
                    "line_number": None,
                    "evidence": None,
                    "recommendation": "Use a declared severity.",
                    "confidence": 0.5,
                }
            ],
        },
    ],
)
def test_analyzer_rejects_invalid_structured_http_response(
    response_body: dict[str, object],
) -> None:
    from app.services.ai_service import AIProviderResponseError

    with pytest.raises(
        AIProviderResponseError,
        match="invalid repository analysis",
    ):
        _run_analyzer_with_mocked_provider(json.dumps(response_body))
