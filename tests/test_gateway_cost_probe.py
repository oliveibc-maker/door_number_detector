import contextlib
import importlib.util
import io
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from requests.structures import CaseInsensitiveDict

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "gateway_cost_probe.py"


def load():
    spec = importlib.util.spec_from_file_location("gateway_cost_probe", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


USAGE = {
    "prompt_tokens": 1000,
    "completion_tokens": 100,
    "cache_read_input_tokens": 400,
    "cache_creation_input_tokens": 500,
}


class FakeSession:
    def __init__(self, status=200, headers=None, body=None):
        self.status, self.headers = status, CaseInsensitiveDict(headers or {})
        self.body = (
            body
            if body is not None
            else {
                "choices": [{"message": {"content": '{"answer": "ok"}'}, "finish_reason": "stop"}],
                "usage": USAGE,
            }
        )
        self.posts = []

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return SimpleNamespace(
            status_code=self.status, headers=self.headers, json=lambda: self.body
        )


class GatewayCostProbeTests(unittest.TestCase):
    def setUp(self):
        self.probe = load()

    def reader(self, session):
        return self.probe.GatewayReader(
            "https://gateway.example", "synthetic-key", "model", session=session
        )

    def test_it_reports_the_cost_headers_and_the_list_price_of_the_call(self):
        headers = {
            "X-LiteLLM-Response-Cost": "0.0",
            "x-litellm-key-spend": "12.5",
            "x-litellm-key-max-budget": "200",
            "x-litellm-model-api-base": "https://provider.example/secret-path",
            "x-litellm-call-id": "abc-123",
            "content-type": "application/json",
        }

        report = self.probe.probe(self.reader(FakeSession(headers=headers)))

        self.assertEqual(report["http_status"], 200)
        self.assertEqual(
            report["cost_related_header_values"],
            {
                "x-litellm-key-max-budget": "200",
                "x-litellm-key-spend": "12.5",
                "x-litellm-response-cost": "0.0",
            },
        )
        # Every name is listed, no other value is.
        self.assertIn("x-litellm-call-id", report["response_header_names"])
        self.assertIn("x-litellm-model-api-base", report["response_header_names"])
        text = json.dumps(report)
        self.assertNotIn("provider.example", text)
        self.assertNotIn("abc-123", text)
        self.assertNotIn("gateway.example", text)
        self.assertNotIn("synthetic-key", text)
        # 100 uncached at $2, 400 read at $0.10, 500 written at $2.50, 100 output at $10.
        self.assertAlmostEqual(report["list_price_estimate_usd"], 0.002490, places=6)
        self.assertEqual(report["usage"]["prompt_tokens"], 1000)

    def test_a_header_value_that_is_not_plain_is_not_shown(self):
        headers = {"x-litellm-response-cost": "https://x.example/?key=secret"}

        report = self.probe.probe(self.reader(FakeSession(headers=headers)))

        self.assertEqual(
            report["cost_related_header_values"],
            {"x-litellm-response-cost": "<not plain, not shown>"},
        )
        self.assertNotIn("secret", json.dumps(report))

    def test_a_gateway_with_no_cost_header_says_so_by_leaving_it_out(self):
        report = self.probe.probe(self.reader(FakeSession(headers={"content-type": "x"})))

        self.assertEqual(report["cost_related_header_values"], {})

    def test_a_gateway_error_is_reported_by_status_without_its_message(self):
        body = {"error": {"type": "auth_error", "message": "secret text"}}

        report = self.probe.probe(self.reader(FakeSession(status=401, body=body)))

        self.assertIn("HTTP 401", report["error"])
        self.assertNotIn("secret", json.dumps(report))

    def limit_session(self, remaining):
        """Two answers whose headers show the tokens the gateway says are left."""

        class Session:
            def __init__(self, outer):
                self.outer, self.posts = outer, []

            def post(self, url, **kwargs):
                self.posts.append((url, kwargs))
                number = len(self.posts) - 1
                usage = [
                    {
                        "prompt_tokens": 9000,
                        "completion_tokens": 10,
                        "cache_creation_input_tokens": 9000,
                    },
                    {
                        "prompt_tokens": 9100,
                        "completion_tokens": 10,
                        "cache_read_input_tokens": 9000,
                        "cache_creation_input_tokens": 100,
                    },
                ][number]
                headers = CaseInsensitiveDict(
                    {
                        "x-ratelimit-remaining-tokens": str(remaining[number]),
                        "x-ratelimit-limit-tokens": "500000",
                        "x-litellm-key-spend": str(40 + number),
                        "x-litellm-response-cost": "0.02",
                        "x-litellm-model-api-base": "https://provider.example/secret",
                    }
                )
                body = {
                    "choices": [{"message": {"content": '{"answer": "ok"}'}}],
                    "usage": usage,
                }
                return SimpleNamespace(status_code=200, headers=headers, json=lambda: body)

        return Session(self)

    def test_two_calls_show_how_a_cached_read_counts_against_the_token_limit(self):
        session = self.limit_session([491_000, 490_900])

        report = self.probe.probe_cache_limits(self.reader(session), words=50)

        first, second = report["calls"]
        self.assertEqual((first["cache_written_tokens"], first["cache_read_tokens"]), (9000, 0))
        self.assertEqual((second["cache_written_tokens"], second["cache_read_tokens"]), (100, 9000))
        self.assertEqual(first["limits"]["x-ratelimit-remaining-tokens"], "491000")
        self.assertEqual(second["limits"]["x-ratelimit-remaining-tokens"], "490900")
        # The tokens the counter dropped between the calls: 100 of the 9,100 the second sent.
        self.assertEqual(report["remaining_tokens_dropped_by_the_second_call"], 100)
        self.assertEqual(report["prompt_tokens_of_the_second_call"], 9100)
        self.assertEqual(report["cache_read_tokens_of_the_second_call"], 9000)
        self.assertNotIn("provider.example", json.dumps(report))
        self.assertNotIn("synthetic-key", json.dumps(report))

    def test_the_second_call_repeats_the_first_and_adds_a_turn(self):
        session = self.limit_session([491_000, 490_900])

        self.probe.probe_cache_limits(self.reader(session), words=50)

        first = session.posts[0][1]["json"]["messages"]
        second = session.posts[1][1]["json"]["messages"]
        self.assertEqual(second[: len(first)], first)  # the same bytes, so a cache can read them
        self.assertEqual(len(second), len(first) + 2)
        self.assertEqual(second[len(first)]["role"], "assistant")
        self.assertNotIn("cache_control", json.dumps(second))  # the agent sends no marker

    def test_a_run_has_its_own_text_so_no_earlier_cache_answers_for_it(self):
        first = self.probe.filler(50, "one")
        second = self.probe.filler(50, "two")

        self.assertNotEqual(first, second)
        self.assertEqual(first, self.probe.filler(50, "one"))

    def test_the_drop_is_unknown_when_the_gateway_reports_no_counter(self):
        session = self.limit_session([491_000, 490_900])
        original = session.post

        def without_counters(url, **kwargs):
            response = original(url, **kwargs)
            response.headers.pop("x-ratelimit-remaining-tokens")
            return response

        session.post = without_counters

        report = self.probe.probe_cache_limits(self.reader(session), words=50)

        self.assertIsNone(report["remaining_tokens_dropped_by_the_second_call"])
        self.assertEqual(report["remaining_dropped_by_counter"], {})

    def test_without_confirm_spend_nothing_is_sent(self):
        out = io.StringIO()
        with (
            mock.patch.object(self.probe, "Config", side_effect=AssertionError("no config")),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(self.probe.main([]), 0)

        self.assertEqual(json.loads(out.getvalue())["calls"], 1)


if __name__ == "__main__":
    unittest.main()
