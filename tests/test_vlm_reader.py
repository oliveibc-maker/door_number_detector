import json
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image

from door_number_detector.core import ocr_backends, vlm_reader
from door_number_detector.core.ocr import DoorNumberOCR, OCRSettings


def response(payload, *, finish="STOP", prompt_tokens=700, output_tokens=60, thoughts=20):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(
        text=text,
        candidates=[SimpleNamespace(finish_reason=SimpleNamespace(name=finish))],
        prompt_feedback=None,
        usage_metadata=SimpleNamespace(
            prompt_token_count=prompt_tokens,
            candidates_token_count=output_tokens,
            thoughts_token_count=thoughts,
        ),
    )


class FakeModels:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def generate_content(self, **kwargs):
        self.requests.append(kwargs)
        return self.responses.pop(0)


class FakeClient:
    def __init__(self, responses):
        self.models = FakeModels(responses)

    @property
    def requests(self):
        return self.models.requests


def gemini_config(**values):
    return SimpleNamespace(
        google_cloud_project=values.get("project", "synthetic-project"),
        google_cloud_location=values.get("location", "global"),
        google_application_credentials=values.get("key", ""),
        https_proxy=values.get("proxy", ""),
    )


class PlateLinesTests(unittest.TestCase):
    def test_boxes_scale_to_pixels_and_legibility_sets_confidence(self):
        payload = {
            "plates": [
                {"text": " 12A ", "box_2d": [200, 100, 260, 300], "on": "door", "legible": True},
                {"text": "7", "box_2d": [0, 0, 50, 50], "on": "gate", "legible": False},
            ]
        }
        lines, dropped = vlm_reader.plate_lines(payload, 640, 640)
        self.assertEqual(dropped, 0)
        self.assertEqual([line[1] for line in lines], [("12A", 0.99), ("7", 0.70)])
        self.assertEqual(
            [[round(x, 1), round(y, 1)] for x, y in lines[0][0]],
            [[64.0, 128.0], [192.0, 128.0], [192.0, 166.4], [64.0, 166.4]],
        )

    def test_invalid_plates_are_dropped_and_counted(self):
        payload = {
            "plates": [
                {"text": "", "box_2d": [0, 0, 10, 10], "on": "door", "legible": True},
                {"text": "12", "box_2d": [0, 0, 10], "on": "door", "legible": True},
                {"text": "12", "box_2d": [10, 10, 20, 10], "on": "door", "legible": True},
                {"text": "12", "box_2d": [0, 0, 10, True], "on": "door", "legible": True},
                "not a plate",
                {"text": "x" * 40, "box_2d": [0, 0, 10, 10], "on": "door", "legible": True},
                {"text": "ok", "box_2d": [0, -5, 10, 2000], "on": "door", "legible": True},
            ]
        }
        lines, dropped = vlm_reader.plate_lines(payload, 100, 100)
        self.assertEqual(dropped, 6)
        self.assertEqual(lines[0][1][0], "ok")
        self.assertEqual(lines[0][0][0], [0.0, 0.0])
        self.assertEqual(lines[0][0][1], [100.0, 0.0])

    def test_payloads_without_a_plate_list_give_nothing(self):
        self.assertEqual(vlm_reader.plate_lines({"plates": "12"}, 10, 10), ([], 0))
        self.assertEqual(vlm_reader.plate_lines(["12"], 10, 10), ([], 0))

    def test_too_many_plates_are_truncated(self):
        payload = {
            "plates": [
                {"text": str(index), "box_2d": [0, 0, 10, 10], "on": "wall", "legible": True}
                for index in range(vlm_reader.MAX_PLATES + 3)
            ]
        }
        lines, dropped = vlm_reader.plate_lines(payload, 10, 10)
        self.assertEqual(len(lines), vlm_reader.MAX_PLATES)
        self.assertEqual(dropped, 3)


class EncodeTests(unittest.TestCase):
    def test_large_images_are_scaled_to_the_maximum_side(self):
        encoded = vlm_reader.encode_jpeg(Image.new("RGB", (1280, 640), "white"), max_side=1024)
        with Image.open(BytesIO(encoded)) as decoded:
            self.assertEqual(decoded.size, (1024, 512))
            self.assertEqual(decoded.format, "JPEG")

    def test_small_images_keep_their_size(self):
        encoded = vlm_reader.encode_jpeg(Image.new("RGB", (640, 640), "white"))
        with Image.open(BytesIO(encoded)) as decoded:
            self.assertEqual(decoded.size, (640, 640))


class GeminiReaderTests(unittest.TestCase):
    def test_reads_plates_through_door_number_ocr_without_upscaling(self):
        plate = {"text": "275", "box_2d": [300, 400, 340, 480], "on": "door", "legible": True}
        client = FakeClient([response({"plates": [plate]})])
        reader = vlm_reader.GeminiReader(client=client)
        ocr = DoorNumberOCR(reader=reader, settings=OCRSettings(upscale=1))

        readings = ocr.extract_observations(Image.new("RGB", (640, 640), "white"))

        self.assertEqual([reading.text for reading in readings], ["275"])
        self.assertEqual(readings[0].number_candidates, ("275",))
        self.assertAlmostEqual(readings[0].confidence, 0.99)
        for actual, expected in zip(readings[0].box, (0.4, 0.3, 0.08, 0.04), strict=True):
            self.assertAlmostEqual(actual, expected)
        request = client.requests[0]
        self.assertEqual(request["model"], "gemini-3.8-flash")
        image_part, instruction = request["contents"]
        self.assertEqual(image_part.inline_data.mime_type, "image/jpeg")
        self.assertEqual(image_part.media_resolution.level.name, "MEDIA_RESOLUTION_HIGH")
        self.assertIn("box_2d", instruction)
        config = request["config"]
        self.assertEqual(config.response_mime_type, "application/json")
        self.assertEqual(config.response_json_schema, vlm_reader.PLATE_SCHEMA)
        self.assertEqual(config.thinking_config.thinking_level.name, "LOW")
        self.assertEqual(reader.usage.calls, 1)
        self.assertEqual(reader.usage.input_tokens, 700)
        self.assertEqual(reader.usage.output_tokens, 80)

    def test_gemini_2_models_get_a_zero_thinking_budget(self):
        reader = vlm_reader.GeminiReader("gemini-2.5-flash", client=FakeClient([]))
        self.assertEqual(reader.config.thinking_config.thinking_budget, 0)
        self.assertIsNone(reader.config.thinking_config.thinking_level)

    def test_blocked_and_invalid_responses_give_no_readings_but_are_counted(self):
        client = FakeClient([response({"plates": []}, finish="SAFETY"), response("{oops")])
        reader = vlm_reader.GeminiReader(client=client, thinking_level="minimal")
        ocr = DoorNumberOCR(reader=reader, settings=OCRSettings(upscale=1))
        image = Image.new("RGB", (64, 64), "white")

        self.assertEqual(ocr.extract_observations(image), [])
        self.assertEqual(ocr.extract_observations(image), [])
        self.assertEqual(reader.usage.refusals, 1)
        self.assertEqual(reader.usage.invalid_responses, 1)
        self.assertEqual(reader.usage.calls, 2)
        self.assertEqual(reader.usage.as_dict()["reader_calls"], 2)

    def test_bad_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            vlm_reader.GeminiReader("", client=FakeClient([]))
        with self.assertRaises(ValueError):
            vlm_reader.GeminiReader(client=FakeClient([]), thinking_level="huge")
        with self.assertRaises(ValueError):
            vlm_reader.GeminiReader(client=FakeClient([]), media_resolution="huge")
        with self.assertRaisesRegex(ValueError, "GOOGLE_CLOUD_PROJECT"):
            vlm_reader.GeminiReader()

    def test_builds_a_vertex_client_with_project_location_and_proxy(self):
        with patch("google.genai.Client") as client:
            vlm_reader.GeminiReader(
                project="synthetic-project", location="europe-west1", proxy="http://proxy:8080"
            )
        kwargs = client.call_args.kwargs
        self.assertTrue(kwargs["vertexai"])
        self.assertEqual(kwargs["project"], "synthetic-project")
        self.assertEqual(kwargs["location"], "europe-west1")
        self.assertIsNone(kwargs["credentials"])
        self.assertEqual(kwargs["http_options"].client_args, {"proxy": "http://proxy:8080"})
        self.assertEqual(kwargs["http_options"].retry_options.attempts, 6)


class FakeSession:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.posts = []

    def post(self, url, *, json, timeout):
        self.posts.append((url, json, timeout))
        payload = self.payloads.pop(0)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)


class LocalVLMReaderTests(unittest.TestCase):
    URL = "http://127.0.0.1:8081/v1/chat/completions"

    def test_only_loopback_http_endpoints_are_accepted(self):
        for url in ("https://127.0.0.1/v1", "http://example.com/v1", "http://10.0.0.5:8081/v1"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                vlm_reader.LocalVLMReader(url, "qwen3-vl", session=FakeSession([]))

    def test_reads_openai_shaped_responses(self):
        payload = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "plates": [
                                    {
                                        "text": "63A",
                                        "bbox_2d": [100, 200, 300, 600],
                                        "on": "wall",
                                        "legible": False,
                                    }
                                ]
                            }
                        )
                    }
                }
            ],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 40},
        }
        session = FakeSession([payload, {"choices": []}])
        reader = vlm_reader.LocalVLMReader(self.URL, "qwen3-vl", session=session)
        ocr = DoorNumberOCR(reader=reader, settings=OCRSettings(upscale=1))

        readings = ocr.extract_observations(Image.new("RGB", (100, 100), "white"))

        self.assertEqual(readings[0].number_candidates, ("63A",))
        self.assertAlmostEqual(readings[0].confidence, 0.70)
        url, request, _ = session.posts[0]
        self.assertEqual(url, self.URL)
        self.assertEqual(request["response_format"]["type"], "json_schema")
        image_part, text_part = request["messages"][0]["content"]
        self.assertEqual(image_part["type"], "image_url")
        self.assertIn("bbox_2d as [x1, y1, x2, y2]", text_part["text"])
        plates = request["response_format"]["json_schema"]["schema"]["properties"]["plates"]
        self.assertEqual(plates["maxItems"], vlm_reader.MAX_PLATES)
        self.assertEqual(plates["items"]["properties"]["bbox_2d"]["maxItems"], 4)
        self.assertEqual(request["chat_template_kwargs"], {"enable_thinking": False})
        # x1, y1, x2, y2 on a 0-1000 scale of a 100 px image.
        self.assertEqual(readings[0].box, (0.1, 0.2, 0.2, 0.4))
        self.assertEqual(ocr.extract_observations(Image.new("RGB", (10, 10), "white")), [])
        self.assertEqual(reader.usage.input_tokens, 1200)
        self.assertEqual(reader.usage.invalid_responses, 1)

    def test_gemma_models_use_the_gemini_box_convention(self):
        plates = {
            "plates": [{"text": "8", "box_2d": [200, 100, 600, 300], "on": "door", "legible": True}]
        }
        payload = {"choices": [{"message": {"content": json.dumps(plates)}}]}
        session = FakeSession([payload])
        reader = vlm_reader.LocalVLMReader(self.URL, "gemma-4-26b-a4b", session=session)
        ocr = DoorNumberOCR(reader=reader, settings=OCRSettings(upscale=1))

        readings = ocr.extract_observations(Image.new("RGB", (100, 100), "white"))

        # ymin, xmin, ymax, xmax: the same place as the Qwen-style box in the test above.
        self.assertEqual(readings[0].box, (0.1, 0.2, 0.2, 0.4))
        request = session.posts[0][1]
        self.assertIn(
            "box_2d as [ymin, xmin, ymax, xmax]", request["messages"][0]["content"][1]["text"]
        )
        items = request["response_format"]["json_schema"]["schema"]["properties"]["plates"]["items"]
        self.assertIn("box_2d", items["properties"])
        with self.assertRaises(ValueError):
            vlm_reader.LocalVLMReader(self.URL, "gemma-4-12b", box_format="pascal")
        qwen_named = vlm_reader.LocalVLMReader(self.URL, "other", box_format="gemini")
        self.assertEqual(qwen_named.box_key, "box_2d")


class FakeGatewaySession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.posts = []

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        outcome = self.responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        status, payload = outcome
        return SimpleNamespace(status_code=status, json=lambda: payload)


def gateway_answer(content, **message):
    return 200, {
        "choices": [{"message": {"content": content} | message, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 700, "completion_tokens": 60},
    }


class GatewayReaderTests(unittest.TestCase):
    URL = "https://gateway.example"
    KEY = "synthetic-key"

    def reader(self, *responses, **options):
        session = FakeGatewaySession(*responses)
        return vlm_reader.GatewayReader(self.URL, self.KEY, session=session, **options), session

    def test_reads_plates_with_structured_output_and_reasoning_effort(self):
        plate = {"text": "63A", "bbox_2d": [100, 200, 300, 600], "on": "wall", "legible": True}
        reader, session = self.reader(gateway_answer(json.dumps({"plates": [plate]})))
        ocr = DoorNumberOCR(reader=reader, settings=OCRSettings(upscale=1))

        readings = ocr.extract_observations(Image.new("RGB", (100, 100), "white"))

        self.assertEqual(readings[0].number_candidates, ("63A",))
        self.assertEqual(readings[0].box, (0.1, 0.2, 0.2, 0.4))
        url, kwargs = session.posts[0]
        self.assertEqual(url, "https://gateway.example/v1/chat/completions")
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer synthetic-key"})
        self.assertFalse(kwargs["allow_redirects"])
        request = kwargs["json"]
        self.assertEqual(request["model"], "gpt-6-luna")
        self.assertEqual(request["reasoning_effort"], "low")
        self.assertTrue(request["response_format"]["json_schema"]["strict"])
        self.assertNotIn("temperature", request)
        self.assertEqual(request["max_tokens"], 4096)
        self.assertEqual(reader.usage.input_tokens, 700)
        self.assertEqual(reader.usage.output_tokens, 60)

    def test_reasoning_effort_can_be_left_out(self):
        reader, session = self.reader(gateway_answer('{"plates": []}'), reasoning_effort="omit")
        reader.ocr(np.zeros((8, 8, 3), dtype=np.uint8))
        self.assertNotIn("reasoning_effort", session.posts[0][1]["json"])

    def test_refusals_and_invalid_answers_are_counted(self):
        reader, _ = self.reader(
            gateway_answer(None, refusal="no"), gateway_answer("{oops"), (200, {"choices": []})
        )
        for _ in range(3):
            self.assertEqual(reader.ocr(np.zeros((8, 8, 3), dtype=np.uint8)), [[]])
        self.assertEqual(reader.usage.refusals, 1)
        self.assertEqual(reader.usage.invalid_responses, 2)

    def test_cache_use_is_counted_from_the_fields_the_gateway_reports(self):
        # The shape the gateway returned in the cache probe of 2026-12-22.
        first = {
            "prompt_tokens": 6484,
            "completion_tokens": 168,
            "prompt_tokens_details": {
                "cached_tokens": 0,
                "text_tokens": 4,
                "cache_write_tokens": 6480,
                "cache_creation_tokens": 6480,
            },
            "cache_creation_input_tokens": 6480,
            "cache_read_input_tokens": 0,
        }
        second = {
            "prompt_tokens": 8000,
            "completion_tokens": 186,
            "prompt_tokens_details": {
                "cached_tokens": 6480,
                "text_tokens": 4,
                "cache_write_tokens": 1516,
                "cache_creation_tokens": 1516,
            },
            "cache_creation_input_tokens": 1516,
            "cache_read_input_tokens": 6480,
        }
        reply = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}
        reader, _ = self.reader((200, reply | {"usage": first}), (200, reply | {"usage": second}))
        for _ in range(2):
            reader.chat([{"role": "user", "content": "x"}], "step", {"type": "object"})

        usage = reader.usage
        self.assertEqual((usage.input_tokens, usage.output_tokens), (14484, 354))
        self.assertEqual((usage.cache_read_tokens, usage.cache_written_tokens), (6480, 7996))
        self.assertEqual(usage.as_dict()["reader_cache_read_tokens"], 6480)
        self.assertEqual(usage.as_dict()["reader_cache_written_tokens"], 7996)

    def test_cache_use_is_found_under_either_name_and_ignores_odd_values(self):
        cases = (
            # OpenAI style: only the details, no writes.
            ({"prompt_tokens": 900, "prompt_tokens_details": {"cached_tokens": 800}}, 800, 0),
            # Anthropic style: only the top-level fields.
            (
                {
                    "prompt_tokens": 900,
                    "cache_read_input_tokens": 300,
                    "cache_creation_input_tokens": 500,
                },
                300,
                500,
            ),
            ({"prompt_tokens": 900}, 0, 0),
            ({}, 0, 0),
            (
                {
                    "cache_read_input_tokens": "many",
                    "cache_creation_input_tokens": -5,
                    "prompt_tokens_details": {"cached_tokens": True, "cache_write_tokens": None},
                },
                0,
                0,
            ),
            ({"prompt_tokens_details": "none", "cache_read_input_tokens": 7}, 7, 0),
        )
        for usage, read, written in cases:
            with self.subTest(usage=usage):
                reply = {"choices": [{"message": {"content": "{}"}}], "usage": usage}
                reader, _ = self.reader((200, reply))
                reader.chat([{"role": "user", "content": "x"}], "step", {"type": "object"})
                self.assertEqual(
                    (reader.usage.cache_read_tokens, reader.usage.cache_written_tokens),
                    (read, written),
                )

    def test_errors_never_carry_the_host_key_or_message(self):
        error = {
            "message": "secret text",
            "type": "bad_request",
            "code": "unsupported",
            "param": "reasoning_effort",
        }
        reader, _ = self.reader(
            (400, {"error": error}),
            (302, None),
            vlm_reader.requests.ConnectionError("gateway.example refused synthetic-key"),
        )
        expected = (
            "HTTP 400 type=bad_request code=unsupported param=reasoning_effort",
            "HTTP 302",
            "ConnectionError",
        )
        for message in expected:
            with self.assertRaises(vlm_reader.GatewayError) as caught:
                reader.ocr(np.zeros((8, 8, 3), dtype=np.uint8))
            self.assertEqual(str(caught.exception), message)
            self.assertIsNone(caught.exception.__cause__)

    def test_base_url_forms_and_rejected_settings(self):
        for url in ("https://g/", "https://g/v1", "https://g/v1/chat/completions"):
            self.assertEqual(vlm_reader.gateway_chat_url(url), "https://g/v1/chat/completions")
        self.assertEqual(
            vlm_reader.gateway_chat_url("http://127.0.0.1:9/litellm"),
            "http://127.0.0.1:9/litellm/v1/chat/completions",
        )
        for url in ("http://gateway.example", "https://user:pw@g", "https://g/?a=1", "ftp://g"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                vlm_reader.gateway_chat_url(url)
        with self.assertRaisesRegex(ValueError, "AI_GATEWAY_API_KEY"):
            vlm_reader.GatewayReader(self.URL, "")
        with self.assertRaises(ValueError):
            vlm_reader.GatewayReader(self.URL, self.KEY, reasoning_effort="huge")

    def test_default_session_ignores_the_proxy_and_uses_the_company_certificate(self):
        reader = vlm_reader.GatewayReader(self.URL, self.KEY, ca_file="company.pem")
        self.assertFalse(reader.session.trust_env)
        self.assertEqual(reader.session.verify, "company.pem")
        retries = reader.session.get_adapter(self.URL).max_retries
        self.assertIn(429, retries.status_forcelist)
        self.assertIn(408, retries.status_forcelist)  # the gateway's own timeout
        self.assertIsNone(retries.allowed_methods)


def door(box, **changes):
    return {"box_2d": box, "kind": "door", "number_visible": "yes", "number_text": " 12 "} | changes


class DoorRecordsTests(unittest.TestCase):
    def test_boxes_become_unit_boxes_sorted_from_the_left(self):
        records, dropped = vlm_reader.door_records(
            {"doors": [door([300, 600, 900, 700]), door([200, 100, 800, 250], kind="gate")]}
        )

        self.assertEqual(dropped, 0)
        self.assertEqual([record["kind"] for record in records], ["gate", "door"])
        for actual, expected in zip(records[0]["box"], (0.1, 0.2, 0.15, 0.6), strict=True):
            self.assertAlmostEqual(actual, expected)
        self.assertEqual(records[1]["number_text"], "12")

    def test_malformed_entries_are_dropped_and_odd_values_defaulted(self):
        payload = {
            "doors": [
                door([0, 0, 10]),
                door([0, 500, 900, 500]),
                door([0, 0, 10, True]),
                "door",
                door(
                    [-5, 900, 2000, 1200],
                    kind="window",
                    number_visible="maybe",
                    number_text="x" * 40,
                ),
                door([0, 0, 10, 10], number_text=7),
            ]
        }

        records, dropped = vlm_reader.door_records(payload)

        self.assertEqual(dropped, 4)
        edge = records[1]
        self.assertEqual(
            (edge["kind"], edge["number_visible"], edge["number_text"]), ("other", "unsure", "")
        )
        self.assertLessEqual(edge["box"][0] + edge["box"][2], 1.0)
        self.assertEqual(edge["box"][1], 0.0)
        self.assertEqual(records[0]["number_text"], "")

    def test_too_many_doors_are_truncated(self):
        payload = {"doors": [door([0, 0, 10, 10])] * (vlm_reader.MAX_DOORS + 2)}
        records, dropped = vlm_reader.door_records(payload)
        self.assertEqual((len(records), dropped), (vlm_reader.MAX_DOORS, 2))

    def test_payloads_without_a_door_list_give_nothing(self):
        self.assertEqual(vlm_reader.door_records({"plates": []}), ([], 0))
        self.assertEqual(vlm_reader.door_records([]), ([], 0))


class GatewayDoorTests(unittest.TestCase):
    IMAGE = np.zeros((8, 8, 3), dtype=np.uint8)

    def reader(self, *responses):
        session = FakeGatewaySession(*responses)
        return vlm_reader.GatewayReader(
            "https://gateway.example", "synthetic-key", session=session
        ), session

    def test_asks_for_every_entrance_with_the_door_schema(self):
        answer = {"doors": [door([350, 200, 850, 400], number_visible="no", number_text="")]}
        reader, session = self.reader(gateway_answer(json.dumps(answer)))

        records = reader.doors(self.IMAGE)

        self.assertEqual([record["kind"] for record in records], ["door"])
        request = session.posts[0][1]["json"]
        schema = request["response_format"]["json_schema"]
        self.assertEqual((schema["name"], schema["strict"]), ("doors", True))
        self.assertEqual(schema["schema"], vlm_reader.DOOR_SCHEMA)
        text = request["messages"][0]["content"][1]["text"]
        self.assertIn("box_2d as [ymin, xmin, ymax, xmax]", text)
        self.assertIn("Do not list windows", text)
        self.assertEqual(request["reasoning_effort"], "low")

    def test_a_refusal_and_a_malformed_answer_list_nothing_and_are_counted(self):
        reader, _ = self.reader(
            gateway_answer(None, refusal="no"),
            gateway_answer('{"doors": [{'),
            gateway_answer(json.dumps({"doors": [door([0, 0, 0, 0])]})),
        )

        for _ in range(3):
            self.assertEqual(reader.doors(self.IMAGE), [])

        self.assertEqual(reader.usage.calls, 3)
        self.assertEqual(reader.usage.refusals, 1)
        self.assertEqual(reader.usage.invalid_responses, 1)
        self.assertEqual(reader.usage.doors_dropped, 1)
        self.assertEqual(reader.usage.as_dict()["reader_doors_dropped"], 1)

    def test_gateway_failures_are_raised_without_details(self):
        reader, _ = self.reader((500, {"error": {"message": "secret"}}))
        with self.assertRaisesRegex(vlm_reader.GatewayError, "^HTTP 500$"):
            reader.doors(self.IMAGE)

    def test_images_become_blue_green_red_arrays(self):
        array = vlm_reader.bgr_array(Image.new("RGB", (3, 2), (10, 20, 30)))
        self.assertEqual(array.shape, (2, 3, 3))
        self.assertEqual(list(array[0, 0]), [30, 20, 10])


class BuildReaderTests(unittest.TestCase):
    def test_gateway_reader_takes_its_settings_from_the_configuration(self):
        config = SimpleNamespace(
            ai_gateway_base_url="https://gateway.example",
            ai_gateway_api_key="synthetic-key",
            ai_gateway_model="",
            ai_gateway_ca_file="",
            ai_gateway_reasoning_effort="none",
        )
        reader = ocr_backends.build_reader("gateway", None, config=config)
        self.assertIsInstance(reader, vlm_reader.GatewayReader)
        self.assertEqual((reader.model, reader.reasoning_effort), ("gpt-6-luna", "none"))
        named = ocr_backends.build_reader("gateway", None, model="alias", config=config)
        self.assertEqual(named.model, "alias")
        with self.assertRaisesRegex(ValueError, "configuration"):
            ocr_backends.build_reader("gateway", None)
        with self.assertRaisesRegex(ValueError, "--model-url"):
            ocr_backends.build_reader("gateway", None, model_url="https://g", config=config)

    def test_gemini_reader_takes_its_settings_from_the_configuration(self):
        config = gemini_config(location="europe-west1", key="key.json", proxy="http://p")
        with patch.object(vlm_reader, "GeminiReader") as reader:
            ocr_backends.build_reader("gemini", None, model="gemini-3.1-flash-lite", config=config)
        reader.assert_called_once_with(
            "gemini-3.1-flash-lite",
            project="synthetic-project",
            location="europe-west1",
            credentials_file="key.json",
            proxy="http://p",
        )

    def test_gemini_reader_defaults_to_flash_and_needs_the_configuration(self):
        with patch.object(vlm_reader, "GeminiReader") as reader:
            ocr_backends.build_reader("gemini", None, config=gemini_config())
        self.assertEqual(reader.call_args.args, ("gemini-3.8-flash",))
        with self.assertRaisesRegex(ValueError, "configuration"):
            ocr_backends.build_reader("gemini", None)

    def test_local_reader_needs_url_and_model(self):
        with self.assertRaisesRegex(ValueError, "--model-url"):
            ocr_backends.build_reader("localvlm", None, model="qwen3-vl")
        reader = ocr_backends.build_reader(
            "localvlm", None, model="qwen3-vl", model_url=LocalVLMReaderTests.URL
        )
        self.assertIsInstance(reader, vlm_reader.LocalVLMReader)

    def test_flag_mixups_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "--model-dir"):
            ocr_backends.build_reader("gemini", Path("models"))
        with self.assertRaisesRegex(ValueError, "--model-url"):
            ocr_backends.build_reader(
                "gemini", None, model_url=LocalVLMReaderTests.URL, config=gemini_config()
            )
        with self.assertRaisesRegex(ValueError, "--model and --model-url"):
            ocr_backends.build_reader("ppocrv5", Path("models"), model="x")
        with self.assertRaisesRegex(ValueError, "unknown reader"):
            ocr_backends.build_reader("tesseract", None)
