from __future__ import annotations

import unittest

import requests

from scripts.provider_retry import post_with_retries


class FakeResponse:
    def __init__(self, status_code: int, headers: dict | None = None) -> None:
        self.status_code = status_code
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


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
