"""Does the gateway price the model? One call, to see the cost it reports (T8 of
docs/agents/worker-trial-plan.md). With --cache-limits, two calls that show how a token read
from the cache counts against the gateway's token limit.

The gateway's budget meter reads $0 after tens of millions of tokens. If the gateway has no
price for the model's name, it records no cost, and the budget never moves. LiteLLM gateways
usually put the cost of a call in a response header. This sends one tiny call through the
same `GatewayReader.chat` path the street agent uses (same model name, schema and reasoning
effort) and prints what the gateway answers about cost, next to what the call would cost at
Anthropic's list price.

With --cache-limits the gateway's headers also show a limit of tokens per minute on the model
(500,000 on 2026-12-22), and the street agent sends about 205 thousand gross tokens a minute
per worker, most of them read from the cache. Whether a cached token counts against that limit
decides how many workers can run. The probe sends a conversation of about 9 thousand tokens,
then the same conversation with one more turn, so that the second call reads the first from
the cache, and prints what the gateway says is left of its tokens after each call.

Without --confirm-spend it prints the plan and sends nothing. With it, the plain call is a few
tokens in and a few hundred out, a tenth of a cent; --cache-limits is about 3 cents. It prints
counts and names only: the
usage fields, the names of all response headers, and the value of a header only when its
name speaks of cost, spend, budget, limit, remaining or tokens and the value is a short
plain word or number. It never prints the URL, the key or the model's text.

    uv run --locked --no-sync python scripts/gateway_cost_probe.py --confirm-spend
"""

import argparse
import json
import random
import re
import sys
import time
from pathlib import Path

# The repository's own code must win over any installed copy.
SRC = Path(__file__).resolve().parents[1] / "src"
if SRC.is_dir():
    sys.path.insert(0, str(SRC))

from door_number_detector.core.config import Config  # noqa: E402
from door_number_detector.core.street_agent import GATEWAY_TIMEOUT_S, REASONING_EFFORT  # noqa: E402
from door_number_detector.core.vlm_reader import (  # noqa: E402
    GatewayError,
    GatewayReader,
    cache_tokens,
)

DEFAULT_MODEL = "Core: Claude Sonnet 5.5"
SHOWN = ("cost", "spend", "budget", "limit", "remaining", "token")
PLAIN = re.compile(r"[A-Za-z0-9.+\-_ ]{1,40}")
# Anthropic's list price for Claude Sonnet 5.5, dollars per million tokens.
LIST_PRICE = {"input": 2.00, "output": 10.00, "cache_read": 0.10, "cache_write": 2.50}
VOCABULARY = (
    "river stone window garden bridge market lantern copper harbour meadow ribbon thunder "
    "pillow orchard canvas engine marble velvet anchor basket candle mirror saddle timber "
    "violin walnut yellow zephyr amber biscuit cobble dolphin ember fountain glacier hammer "
    "island jasmine kettle ladder magnet needle oyster pepper quartz rabbit scarlet turnip "
    "umbrella voyage willow yarrow zenith apricot beacon cabinet drizzle eclipse feather"
).split()
ANSWER = '{"answer": "ok"}'
SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}


class Recorder:
    """A session that keeps the last response, to read its headers."""

    def __init__(self, session):
        self.inner = session
        self.last = None

    def post(self, *args, **kwargs):
        self.last = self.inner.post(*args, **kwargs)
        return self.last


def numbers(value: object, prefix: str = "") -> dict[str, float]:
    """Every numeric field of a `usage` dict, nested ones as `a.b`."""
    found: dict[str, float] = {}
    if isinstance(value, dict):
        for key, item in value.items():
            found.update(numbers(item, f"{prefix}{key}."))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        found[prefix.rstrip(".")] = value
    return found


def header_report(headers) -> tuple[list[str], dict[str, str]]:
    """The names of every header, and the values of those about cost that are plain."""
    names = sorted(str(name).lower() for name in headers)
    shown = {}
    for name in names:
        if any(word in name for word in SHOWN):
            value = str(headers.get(name, ""))
            shown[name] = value if PLAIN.fullmatch(value) else "<not plain, not shown>"
    return names, shown


def list_price_usd(usage: dict) -> float:
    """What the call costs at Anthropic's list price, from its usage."""
    read, written = cache_tokens(usage)
    prompt = int(usage.get("prompt_tokens", 0) or 0)
    uncached = max(0, prompt - read - written)
    output = int(usage.get("completion_tokens", 0) or 0)
    dollars = (
        uncached * LIST_PRICE["input"]
        + read * LIST_PRICE["cache_read"]
        + written * LIST_PRICE["cache_write"]
        + output * LIST_PRICE["output"]
    )
    return dollars / 1_000_000


def filler(words: int, nonce: str) -> str:
    """Text that is new to the gateway's cache in every run (the nonce) and the same across
    the calls of one run."""
    rng = random.Random(nonce)
    return f"Probe run {nonce}. " + " ".join(rng.choice(VOCABULARY) for _ in range(words))


def _number(value: object) -> int | None:
    try:
        return int(float(str(value)))
    except ValueError:
        return None


def probe_cache_limits(reader: GatewayReader, *, words: int = 7000) -> dict[str, object]:
    """Two calls, the second repeating the first and adding a turn, and what the gateway says
    is left of its tokens after each."""
    recorder = Recorder(reader.session)
    reader.session = recorder
    nonce = str(int(time.time() * 1000))
    ask = 'Reply with the JSON {"answer": "ok"} and nothing else.'
    first = [{"role": "user", "content": f"{filler(words, nonce)}\n\n{ask}"}]
    second = [
        *first,
        {"role": "assistant", "content": ANSWER},
        {"role": "user", "content": f"Once more. {ask}"},
    ]
    result: dict[str, object] = {
        "model": reader.model,
        "reasoning_effort": reader.reasoning_effort,
        "prefix_words": words,
    }
    calls: list[dict[str, object]] = []
    result["calls"] = calls
    estimate = 0.0
    for number, messages in enumerate((first, second), start=1):
        started = time.monotonic()
        try:
            reader.chat(messages, "probe", SCHEMA, max_tokens=2048)
        except GatewayError as exc:
            result["error"] = f"call {number}: {exc}"
            return result
        response = recorder.last
        try:
            usage = response.json().get("usage") or {}
        except (ValueError, AttributeError):
            usage = {}
        _, shown = header_report(response.headers)
        read, written = cache_tokens(usage)
        estimate += list_price_usd(usage)
        calls.append(
            {
                "call": number,
                "seconds": round(time.monotonic() - started, 1),
                "http_status": response.status_code,
                "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
                "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
                "cache_read_tokens": read,
                "cache_written_tokens": written,
                "limits": {
                    name: value
                    for name, value in shown.items()
                    if "remaining" in name
                    or name in ("x-litellm-key-spend", "x-litellm-response-cost")
                },
            }
        )
    dropped: dict[str, int | None] = {}
    for name, value in calls[0]["limits"].items():  # type: ignore[attr-defined]
        if "remaining" in name:
            before, after = _number(value), _number(calls[1]["limits"].get(name))  # type: ignore[attr-defined]
            dropped[name] = None if before is None or after is None else before - after
    result["remaining_dropped_by_counter"] = dropped
    result["remaining_tokens_dropped_by_the_second_call"] = dropped.get(
        "x-ratelimit-remaining-tokens"
    )
    result["prompt_tokens_of_the_second_call"] = calls[1]["prompt_tokens"]
    result["cache_read_tokens_of_the_second_call"] = calls[1]["cache_read_tokens"]
    result["list_price_estimate_usd"] = round(estimate, 6)
    return result


def probe(reader: GatewayReader) -> dict[str, object]:
    recorder = Recorder(reader.session)
    reader.session = recorder
    result: dict[str, object] = {"model": reader.model, "reasoning_effort": reader.reasoning_effort}
    try:
        reader.chat(
            [{"role": "user", "content": 'Reply with the JSON {"answer": "ok"} and nothing else.'}],
            "probe",
            SCHEMA,
            max_tokens=2048,
        )
    except GatewayError as exc:
        result["error"] = str(exc)  # the status and code only, never the message
        return result
    response = recorder.last
    result["http_status"] = response.status_code
    try:
        usage = response.json().get("usage") or {}
    except (ValueError, AttributeError):
        usage = {}
    result["usage"] = numbers(usage)
    names, shown = header_report(response.headers)
    result["response_header_names"] = names
    result["cost_related_header_values"] = shown
    result["list_price_estimate_usd"] = round(list_price_usd(usage), 6)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--reasoning-effort", default=REASONING_EFFORT)
    parser.add_argument("--confirm-spend", action="store_true", help="send the call or calls")
    parser.add_argument(
        "--cache-limits",
        action="store_true",
        help="two calls, to see how cached tokens count against the token limit",
    )
    parser.add_argument(
        "--prefix-words", type=int, default=7000, help="words of text, with --cache-limits"
    )
    parser.add_argument("--output", help="write the result JSON here (counts and names only)")
    args = parser.parse_args(argv)
    if not args.confirm_spend:
        print(
            json.dumps(
                {
                    "model": args.model,
                    "reasoning_effort": args.reasoning_effort,
                    "calls": 2 if args.cache_limits else 1,
                    "about_usd": 0.03 if args.cache_limits else 0.001,
                    "to_send": "add --confirm-spend",
                },
                indent=2,
            )
        )
        return 0
    config = Config()
    reader = GatewayReader(
        config.ai_gateway_base_url,
        config.ai_gateway_api_key,
        args.model,
        ca_file=config.ai_gateway_ca_file,
        reasoning_effort=args.reasoning_effort,
        timeout=GATEWAY_TIMEOUT_S,
    )
    if args.cache_limits:
        report = probe_cache_limits(reader, words=args.prefix_words)
    else:
        report = probe(reader)
    text = json.dumps(report, indent=2)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)
    return 1 if "error" in report else 0


if __name__ == "__main__":
    sys.exit(main())
