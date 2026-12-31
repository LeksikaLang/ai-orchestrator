from __future__ import annotations

import json
import unittest

import requests

from scripts.provider_retry import (
    ModelRoutingError,
    ResponseValidationError,
    extract_chat_completion_text,
    post_with_model_fallback,
    post_with_provider_fallback,
    post_with_retries,
)


class FakeResponse:
    def __init__(self, status_code: int, headers: dict | None = None) -> None:
        self.status_code = status_code
        self.headers = headers or {}
        self.payload = (
            {"choices": [{"message": {"content": "ok"}}]}
            if status_code < 400 else {}
        )

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)

    def json(self):
        return getattr(self, "payload", {})


class ProviderRetryTests(unittest.TestCase):
    def call(self, request_fn, **kwargs):
        return post_with_retries(
            "https://provider.invalid/chat/completions",
            headers={"Authorization": "Bearer test"},
            json_body={"model": "test"},
            request_fn=request_fn,
            sleep_fn=kwargs.pop("sleep_fn", lambda _seconds: None),
            **kwargs,
        )

    def test_retries_503_then_returns_success(self) -> None:
        responses = [FakeResponse(503), FakeResponse(200)]
        delays: list[float] = []

        def request_fn(*_args, **_kwargs):
            return responses.pop(0)

        result = self.call(
            request_fn,
            base_delay_seconds=2,
            sleep_fn=delays.append,
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(delays, [2])

    def test_respects_retry_after_but_caps_wait(self) -> None:
        responses = [
            FakeResponse(429, {"Retry-After": "1000"}),
            FakeResponse(200),
        ]
        delays: list[float] = []

        def request_fn(*_args, **_kwargs):
            return responses.pop(0)

        self.call(
            request_fn,
            base_delay_seconds=2,
            max_delay_seconds=30,
            sleep_fn=delays.append,
        )
        self.assertEqual(delays, [30])

    def test_retries_connection_timeout(self) -> None:
        attempts = 0
        delays: list[float] = []

        def request_fn(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise requests.Timeout("slow provider")
            return FakeResponse(200)

        result = self.call(
            request_fn,
            base_delay_seconds=3,
            sleep_fn=delays.append,
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(attempts, 2)
        self.assertEqual(delays, [3])

    def test_does_not_retry_non_transient_400(self) -> None:
        attempts = 0

        def request_fn(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            return FakeResponse(400)

        with self.assertRaises(requests.HTTPError):
            self.call(request_fn)
        self.assertEqual(attempts, 1)


    def test_model_router_switches_on_429_without_waiting(self) -> None:
        requests_seen: list[str] = []
        responses = [FakeResponse(429), FakeResponse(200)]

        def request_fn(_url, *, json, **_kwargs):
            requests_seen.append(json["model"])
            return responses.pop(0)

        response, model = post_with_model_fallback(
            "https://provider.invalid/chat/completions",
            headers={"Authorization": "Bearer test"},
            json_body={"model": "primary", "messages": []},
            model_ids=["primary", "fallback"],
            request_fn=request_fn,
            sleep_fn=lambda _seconds: self.fail("429 should switch models immediately"),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(model, "fallback")
        self.assertEqual(requests_seen, ["primary", "fallback"])

    def test_model_router_aborts_on_project_wide_spend_cap(self) -> None:
        calls: list[str] = []
        blocked = FakeResponse(429)
        blocked.payload = {"error": {"message": "Project spend cap exceeded"}}

        def request_fn(_url, *, json, **_kwargs):
            calls.append(json["model"])
            return blocked

        with self.assertRaisesRegex(ModelRoutingError, "Project-wide"):
            post_with_model_fallback(
                "https://provider.invalid/chat/completions",
                headers={"Authorization": "Bearer test"},
                json_body={"messages": []},
                model_ids=["primary", "fallback"],
                request_fn=request_fn,
                sleep_fn=lambda _seconds: None,
            )
        self.assertEqual(calls, ["primary"])


    def test_rate_limited_model_is_skipped_for_rest_of_run(self) -> None:
        unavailable: set[str] = set()
        calls: list[str] = []
        first_responses = [FakeResponse(429), FakeResponse(200)]

        def first_request(_url, *, json, **_kwargs):
            calls.append(json["model"])
            return first_responses.pop(0)

        post_with_model_fallback(
            "https://provider.invalid/chat/completions",
            headers={},
            json_body={"messages": []},
            model_ids=["primary", "fallback"],
            unavailable_models=unavailable,
            request_fn=first_request,
            sleep_fn=lambda _seconds: None,
        )
        self.assertEqual(unavailable, {"primary"})

        def second_request(_url, *, json, **_kwargs):
            calls.append(json["model"])
            return FakeResponse(200)

        _response, selected = post_with_model_fallback(
            "https://provider.invalid/chat/completions",
            headers={},
            json_body={"messages": []},
            model_ids=["primary", "fallback"],
            unavailable_models=unavailable,
            request_fn=second_request,
        )
        self.assertEqual(selected, "fallback")
        self.assertEqual(calls, ["primary", "fallback", "fallback"])

    def test_transiently_failing_model_is_skipped_for_rest_of_run(self) -> None:
        unavailable: set[str] = set()
        calls: list[str] = []
        responses = [FakeResponse(503), FakeResponse(503), FakeResponse(200)]

        def request_fn(_url, *, json, **_kwargs):
            calls.append(json["model"])
            return responses.pop(0)

        response, selected = post_with_model_fallback(
            "https://provider.invalid/chat/completions",
            headers={},
            json_body={"messages": []},
            model_ids=["primary", "fallback"],
            unavailable_models=unavailable,
            max_retries=1,
            base_delay_seconds=0,
            request_fn=request_fn,
            sleep_fn=lambda _seconds: None,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(selected, "fallback")
        self.assertEqual(unavailable, {"primary"})
        self.assertEqual(calls, ["primary", "primary", "fallback"])

        second_calls: list[str] = []
        _response, second_selected = post_with_model_fallback(
            "https://provider.invalid/chat/completions",
            headers={},
            json_body={"messages": []},
            model_ids=["primary", "fallback"],
            unavailable_models=unavailable,
            request_fn=lambda _url, *, json, **_kwargs: (
                second_calls.append(json["model"]) or FakeResponse(200)
            ),
        )
        self.assertEqual(second_selected, "fallback")
        self.assertEqual(second_calls, ["fallback"])

    def test_model_router_uses_primary_when_it_succeeds(self) -> None:
        calls: list[str] = []

        def request_fn(_url, *, json, **_kwargs):
            calls.append(json["model"])
            return FakeResponse(200)

        response, model = post_with_model_fallback(
            "https://provider.invalid/chat/completions",
            headers={},
            json_body={"messages": []},
            model_ids=["primary", "fallback"],
            request_fn=request_fn,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(model, "primary")
        self.assertEqual(calls, ["primary"])

    def test_provider_router_skips_invalid_key_and_uses_next_vendor(self) -> None:
        providers_seen: list[str] = []

        def request_fn(url, *, json, headers, **_kwargs):
            providers_seen.append(url)
            if "bad-provider.invalid" in url:
                response = FakeResponse(401)
                response.payload = {"error": {"message": "Invalid API key"}}
                return response
            return FakeResponse(200)

        unavailable: set[str] = set()
        response, provider, model = post_with_provider_fallback(
            [
                {
                    "slug": "bad-provider",
                    "base_url": "https://bad-provider.invalid/v1",
                    "api_key": "bad-key",
                    "model_ids": ["bad-model"],
                },
                {
                    "slug": "good-provider",
                    "base_url": "https://good-provider.invalid/v1",
                    "api_key": "good-key",
                    "model_ids": ["good-model"],
                },
            ],
            json_body={"messages": []},
            unavailable_models=unavailable,
            request_fn=request_fn,
            sleep_fn=lambda _seconds: None,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(provider, "good-provider")
        self.assertEqual(model, "good-model")
        self.assertEqual(len(providers_seen), 2)
        self.assertIn("bad-provider::bad-model", unavailable)

    def test_provider_router_circuit_breaks_all_models_on_project_billing_block(self) -> None:
        unavailable: set[str] = set()
        calls: list[str] = []
        blocked = FakeResponse(429)
        blocked.payload = {"error": {"message": "Project spend cap exceeded"}}

        def request_fn(url, *, json, **_kwargs):
            calls.append(json["model"])
            return blocked if "blocked.invalid" in url else FakeResponse(200)

        response, provider, model = post_with_provider_fallback(
            [
                {
                    "slug": "blocked",
                    "base_url": "https://blocked.invalid/v1",
                    "api_key": "blocked-key",
                    "model_ids": ["model-a", "model-b"],
                },
                {
                    "slug": "backup",
                    "base_url": "https://backup.invalid/v1",
                    "api_key": "backup-key",
                    "model_ids": ["backup-model"],
                },
            ],
            json_body={"messages": []},
            unavailable_models=unavailable,
            request_fn=request_fn,
            sleep_fn=lambda _seconds: None,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(provider, "backup")
        self.assertEqual(model, "backup-model")
        self.assertEqual(unavailable, {"blocked::model-a", "blocked::model-b"})
        self.assertEqual(calls, ["model-a", "backup-model"])

    def test_provider_router_moves_to_next_vendor_after_rate_limit(self) -> None:
        calls: list[str] = []

        def request_fn(url, **_kwargs):
            calls.append(url)
            return FakeResponse(429) if "limited.invalid" in url else FakeResponse(200)

        response, provider, _model = post_with_provider_fallback(
            [
                {
                    "slug": "limited",
                    "base_url": "https://limited.invalid/v1",
                    "api_key": "limited-key",
                    "model_ids": ["limited-model"],
                },
                {
                    "slug": "available",
                    "base_url": "https://available.invalid/v1",
                    "api_key": "available-key",
                    "model_ids": ["available-model"],
                },
            ],
            json_body={"messages": []},
            request_fn=request_fn,
            sleep_fn=lambda _seconds: None,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(provider, "available")
        self.assertEqual(calls, [
            "https://limited.invalid/v1/chat/completions",
            "https://available.invalid/v1/chat/completions",
        ])


    def test_extracts_content_block_and_responses_api_shapes(self) -> None:
        blocks = FakeResponse(200)
        blocks.payload = {
            "choices": [{
                "message": {
                    "content": [
                        {"type": "text", "text": "first"},
                        {"type": "output_text", "text": "second"},
                    ]
                }
            }]
        }
        self.assertEqual(extract_chat_completion_text(blocks), "first\nsecond")

        responses_api = FakeResponse(200)
        responses_api.payload = {"output_text": "Responses API text"}
        self.assertEqual(extract_chat_completion_text(responses_api), "Responses API text")

        gemini = FakeResponse(200)
        gemini.payload = {
            "candidates": [{
                "content": {"parts": [{"text": "Gemini native text"}]}
            }]
        }
        self.assertEqual(extract_chat_completion_text(gemini), "Gemini native text")

    def test_model_router_switches_on_unexpected_http_200_schema(self) -> None:
        calls: list[str] = []
        invalid = FakeResponse(200)
        invalid.payload = {"id": "request-1", "status": "completed", "result": []}

        def request_fn(_url, *, json, **_kwargs):
            calls.append(json["model"])
            return invalid if json["model"] == "primary" else FakeResponse(200)

        unavailable: set[str] = set()
        response, selected = post_with_model_fallback(
            "https://provider.invalid/chat/completions",
            headers={},
            json_body={"messages": []},
            model_ids=["primary", "fallback"],
            unavailable_models=unavailable,
            request_fn=request_fn,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(selected, "fallback")
        self.assertEqual(calls, ["primary", "fallback"])
        self.assertEqual(unavailable, {"primary"})

    def test_model_router_switches_on_empty_http_200_content(self) -> None:
        calls: list[str] = []
        empty = FakeResponse(200)
        empty.payload = {"choices": [{"message": {"content": ""}}]}

        def request_fn(_url, *, json, **_kwargs):
            calls.append(json["model"])
            return empty if json["model"] == "empty" else FakeResponse(200)

        _response, selected = post_with_model_fallback(
            "https://provider.invalid/chat/completions",
            headers={},
            json_body={"messages": []},
            model_ids=["empty", "healthy"],
            request_fn=request_fn,
        )
        self.assertEqual(selected, "healthy")
        self.assertEqual(calls, ["empty", "healthy"])

    def test_task_validator_failure_switches_to_next_model(self) -> None:
        calls: list[str] = []
        invalid_json = FakeResponse(200)
        invalid_json.payload = {"choices": [{"message": {"content": "{not-json}"}}]}

        def request_fn(_url, *, json, **_kwargs):
            calls.append(json["model"])
            if json["model"] == "bad-json":
                return invalid_json
            result = FakeResponse(200)
            result.payload = {"choices": [{"message": {"content": '{"paths":["src/main.py"]}'}}]}
            return result

        def require_json(response):
            raw = extract_chat_completion_text(response)
            try:
                json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ResponseValidationError("model did not return valid task JSON") from exc

        _response, selected = post_with_model_fallback(
            "https://provider.invalid/chat/completions",
            headers={},
            json_body={"messages": []},
            model_ids=["bad-json", "good-json"],
            request_fn=request_fn,
            response_validator=require_json,
        )
        self.assertEqual(selected, "good-json")
        self.assertEqual(calls, ["bad-json", "good-json"])

    def test_provider_router_switches_vendor_after_invalid_http_200(self) -> None:
        bad = FakeResponse(200)
        bad.payload = {"choices": []}
        providers: list[str] = []

        def request_fn(url, **_kwargs):
            providers.append(url)
            return bad if "bad.invalid" in url else FakeResponse(200)

        unavailable: set[str] = set()
        response, provider, model = post_with_provider_fallback(
            [
                {
                    "slug": "bad",
                    "base_url": "https://bad.invalid/v1",
                    "api_key": "bad-key",
                    "model_ids": ["bad-model"],
                },
                {
                    "slug": "good",
                    "base_url": "https://good.invalid/v1",
                    "api_key": "good-key",
                    "model_ids": ["good-model"],
                },
            ],
            json_body={"messages": []},
            unavailable_models=unavailable,
            request_fn=request_fn,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual((provider, model), ("good", "good-model"))
        self.assertEqual(len(providers), 2)
        self.assertIn("bad::bad-model", unavailable)

    def test_retry_budget_is_bounded(self) -> None:
        attempts = 0
        delays: list[float] = []

        def request_fn(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            return FakeResponse(503)

        with self.assertRaises(requests.HTTPError):
            self.call(
                request_fn,
                max_retries=2,
                base_delay_seconds=1,
                sleep_fn=delays.append,
            )
        self.assertEqual(attempts, 3)
        self.assertEqual(delays, [1, 2])


if __name__ == "__main__":
    unittest.main()
