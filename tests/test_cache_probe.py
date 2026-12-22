import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "cache_probe.py"


def load():
    spec = importlib.util.spec_from_file_location("cache_probe", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


STEP = {"action": "answer", "number": None, "sure": False, "reasoning": "synthetic"}


def answer(usage):
    return 200, {
        "choices": [{"message": {"content": json.dumps(STEP)}, "finish_reason": "stop"}],
        "usage": usage,
    }


class FakeSession:
    """Plays a gateway that caches: a call reads what the previous call wrote."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.posts = []

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        outcome = self.responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        status, payload = outcome
        return SimpleNamespace(status_code=status, json=lambda: payload)


def blocks(message):
    content = message["content"]
    return content if isinstance(content, list) else []


class CacheProbeTests(unittest.TestCase):
    URL = "https://gateway.example"

    def setUp(self):
        self.probe = load()

    def reader(self, responses):
        session = FakeSession(responses)
        reader = self.probe.ProbeReader(self.URL, "synthetic-key", "model", session=session)
        return reader, session

    def test_marker_sits_on_the_last_block_only(self):
        reader, _ = self.reader([])
        reply = json.dumps(STEP)
        messages = self.probe.conversation(reader, "abc", [reply, reply], marked=True)
        marked = [
            (index, position)
            for index, message in enumerate(messages)
            for position, block in enumerate(blocks(message))
            if "cache_control" in block
        ]
        last = len(messages) - 1
        self.assertEqual(marked, [(last, len(blocks(messages[last])) - 1)])
        self.assertEqual(messages[last]["content"][-1]["cache_control"], {"type": "ephemeral"})

    def test_plain_conversation_has_no_marker(self):
        reader, _ = self.reader([])
        messages = self.probe.conversation(reader, "abc", ["{}"], marked=False)
        self.assertNotIn("cache_control", json.dumps(messages))

    def test_a_longer_conversation_repeats_the_earlier_bytes(self):
        reader, _ = self.reader([])
        reply = json.dumps(STEP)
        short = self.probe.conversation(reader, "abc", [reply], marked=True)
        longer = self.probe.conversation(reader, "abc", [reply, reply], marked=True)
        # Only the marker moves: take it off and the shorter conversation is a prefix.
        for message in short:
            for block in blocks(message):
                block.pop("cache_control", None)
        self.assertEqual(longer[: len(short)], short)
        self.assertEqual(len(longer), len(short) + 2)

    def test_runs_differ_so_no_earlier_cache_can_answer(self):
        reader, _ = self.reader([])
        first = self.probe.conversation(reader, "one", [], marked=True)
        second = self.probe.conversation(reader, "two", [], marked=True)
        self.assertNotEqual(first[0], second[0])
        self.assertNotEqual(first[1], second[1])

    def test_series_reports_every_usage_field_and_the_cache_read(self):
        usages = [
            {"prompt_tokens": 5000, "completion_tokens": 300, "cache_creation_input_tokens": 5000},
            {
                "prompt_tokens": 6500,
                "completion_tokens": 300,
                "cache_read_input_tokens": 5000,
                "prompt_tokens_details": {"cached_tokens": 5000, "text_tokens": 1500},
            },
        ]
        reader, session = self.reader([answer(u) for u in usages])
        results = self.probe.run_series(reader, "marked", 2, marked=True, pause=0)
        self.assertEqual(len(session.posts), 2)
        self.assertEqual(results[0]["cache_written_tokens"], 5000)
        self.assertEqual(results[0]["cache_read_tokens"], 0)
        self.assertEqual(results[1]["cache_read_tokens"], 5000)
        self.assertEqual(results[1]["usage"]["prompt_tokens_details.text_tokens"], 1500)
        # The second request carries the model's first reply as the assistant turn.
        sent = session.posts[1][1]["json"]["messages"]
        self.assertEqual(sent[2], {"role": "assistant", "content": json.dumps(STEP)})
        self.assertEqual(sent[-1]["content"][-1]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("cache_control", json.dumps(sent[:-1]))

    def test_request_uses_the_agents_schema_and_effort(self):
        reader, session = self.reader([answer({})])
        self.probe.run_series(reader, "plain", 1, marked=False, pause=0)
        request = session.posts[0][1]["json"]
        self.assertEqual(request["response_format"]["json_schema"]["name"], "step")
        self.assertTrue(request["response_format"]["json_schema"]["strict"])
        self.assertEqual(request["messages"][0]["role"], "system")

    def test_a_refused_marker_is_reported_without_the_response_text(self):
        body = {"error": {"type": "invalid_request_error", "message": "secret text"}}
        reader, _ = self.reader([(400, body)])
        results = self.probe.run_series(reader, "marked", 3, marked=True, pause=0)
        self.assertEqual(len(results), 1)
        self.assertIn("HTTP 400", results[0]["error"])
        self.assertNotIn("secret", json.dumps(results))

    def test_verdict(self):
        def call(series, read):
            return {"series": series, "error": "", "cache_read_tokens": read}

        works = [call("marked", 0), call("marked", 4000), call("marked", 6000)]
        verdict = self.probe.verdict(works + [call("plain", 0), call("plain", 0)])
        self.assertTrue(verdict["markers_work"])
        self.assertFalse(verdict["gateway_caches_without_markers"])
        none = self.probe.verdict([call("marked", 0)] * 3 + [call("plain", 0), call("plain", 900)])
        self.assertFalse(none["markers_work"])
        self.assertTrue(none["gateway_caches_without_markers"])

    def test_without_confirm_spend_nothing_is_sent(self):
        out = io.StringIO()
        with (
            mock.patch.object(self.probe, "Config", side_effect=AssertionError("no config")),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(self.probe.main([]), 0)
        plan = json.loads(out.getvalue())
        self.assertEqual(plan["street_view_calls"], 0)
        self.assertEqual(plan["marked_calls"] + plan["plain_calls"], 5)

    def test_main_writes_counts_only(self):
        usage = {"prompt_tokens": 100, "completion_tokens": 5}
        session = FakeSession([answer(usage)] * 5)
        config = SimpleNamespace(
            ai_gateway_base_url=self.URL,
            ai_gateway_api_key="synthetic-key",
            ai_gateway_ca_file="",
        )

        class Reader(self.probe.ProbeReader):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, session=session, **kwargs)

        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "out.json"
            with (
                mock.patch.object(self.probe, "Config", return_value=config),
                mock.patch.object(self.probe, "ProbeReader", Reader),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                code = self.probe.main(["--confirm-spend", "--pause", "0", "--output", str(target)])
            report = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(report["verdict"]["calls_sent"], 5)
        self.assertEqual(len(session.posts), 5)
        self.assertNotIn("synthetic-key", json.dumps(report))
        self.assertNotIn("gateway.example", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
