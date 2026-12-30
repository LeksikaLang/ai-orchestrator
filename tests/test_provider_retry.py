from __future__ import annotations

import unittest

import requests

from scripts.provider_retry import ModelRoutingError, post_with_model_fallback, post_with_retries


class FakeResponse:
    def __init__(self, status_code: int, headers: dict | None = None) -> None:
        self.status_code = status_code
        self.headers = headers or {}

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
