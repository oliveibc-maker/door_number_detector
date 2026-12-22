import base64
import importlib.util
import itertools
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO, StringIO
from pathlib import Path
from unittest import mock

import pandas as pd
import requests
from openpyxl import Workbook, load_workbook
from PIL import Image

from door_number_detector.core import street_agent as agent
from door_number_detector.core.address_points import AddressPoint
from door_number_detector.core.google_street_view import (
    CameraPosition,
    NoImageryAvailable,
    StreetViewFetcher,
)
from door_number_detector.core.vlm_reader import GatewayReader

LATITUDE, LONGITUDE = 41.0, -8.0
BLIND_TEST = Path(__file__).resolve().parent.parent / "scripts" / "blind_test.py"


def blind_test():
    spec = importlib.util.spec_from_file_location("blind_test", BLIND_TEST)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def step(action="view", **fields):
    base = {
        "reasoning": "synthetic",
        "action": action,
        "panorama": "A",
        "aim": "pin",
        "map_x": 0,
        "map_y": 0,
        "view": 0,
        "view_x": 0,
        "view_y": 0,
        "heading": 0,
        "pitch": 0,
        "fov": 40,
        "number": "",
        "read_in_view": 0,
        "map_label": "none",
        "neighbours_read": "none",
        "sure": "none",
        "decided_by": "none",
        "pin_misplaced": "none",
    }
    return {**base, **fields}


def answer(number, sure="sure", read_in_view=1, map_label="no", neighbours_read="no"):
    return step(
        "answer",
        number=number,
        read_in_view=read_in_view,
        map_label=map_label,
        neighbours_read=neighbours_read,
        sure=sure,
        decided_by="pin on the building",
        pin_misplaced="no",
    )


class Response:
    def __init__(self, body, status=200, headers=None, content=b""):
        self.status_code = status
        self.headers = headers or {}
        self.content = content
        self._body = body

    def json(self):
        return self._body


class Gateway:
    """A gateway session answering with the scripted steps; the last one repeats."""

    def __init__(self, *steps, usages=()):
        self.steps = list(steps)
        self.usages = list(usages)  # the usage of each call in turn; none: 100 in, 10 out
        self.requests = []

    def post(self, url, json=None, **kwargs):
        self.requests.append(_copy(json))
        reply = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        usage = (
            self.usages.pop(0) if self.usages else {"prompt_tokens": 100, "completion_tokens": 10}
        )
        return Response({"choices": [{"message": {"content": _dumps(reply)}}], "usage": usage})

    def texts(self):
        found = []
        for request in self.requests:
            for message in request["messages"]:
                content = message["content"]
                if isinstance(content, str):
                    found.append(content)
                else:
                    found += [part["text"] for part in content if part["type"] == "text"]
        return "\n".join(found)


def view_pictures(gateway):
    """The sizes of the pictures the last request shows after the three maps."""
    parts = [
        part["image_url"]["url"]
        for message in gateway.requests[-1]["messages"]
        for part in (message["content"] if isinstance(message["content"], list) else [])
        if part["type"] == "image_url"
    ]
    return [
        Image.open(BytesIO(base64.standard_b64decode(url.split(",", 1)[1]))).size
        for url in parts[3:]
    ]


def _dumps(value):
    return json.dumps(value)


def _copy(value):
    return json.loads(json.dumps(value))


class Register:
    """A stand-in for `AddressPoints` holding the given synthetic points."""

    def __init__(self, *points):
        self.points = list(points)

    def near(self, latitude, longitude, radius_m):
        return self.points


def register_point(number, distance_m):
    return AddressPoint((number,), distance_m, LATITUDE, LONGITUDE, "Rua Sintetica", "4800-000")


class StreetView:
    """Two panoramas on an east-west road 8 m south of the pin."""

    def __init__(self, fallback=False):
        self.fallback = fallback
        self.images = []

    def resolve_camera(self, latitude, longitude):
        if self.fallback:
            return CameraPosition(latitude, longitude, None, True)
        east = longitude >= LONGITUDE
        position = StreetViewFetcher._offset_coordinate(LATITUDE, LONGITUDE, 180, 8)
        position = StreetViewFetcher._offset_coordinate(*position, 90 if east else 270, 6)
        return CameraPosition(*position, 90.0, False, "east" if east else "west", "2024-05")

    def get_image(self, camera, heading, pitch, fov):
        self.images.append((camera.pano_id, heading, pitch, fov))
        return Image.new("RGB", (64, 64), (10, 20, 30))


class NoImages(StreetView):
    """Panoramas whose pictures never arrive."""

    def get_image(self, camera, heading, pitch, fov):
        super().get_image(camera, heading, pitch, fov)
        return None


class FirstImageMissing(StreetView):
    def get_image(self, camera, heading, pitch, fov):
        image = super().get_image(camera, heading, pitch, fov)
        return None if len(self.images) == 1 else image


class NoStreetView(StreetView):
    def resolve_camera(self, latitude, longitude):
        raise NoImageryAvailable("synthetic")


class Maps:
    def __init__(self):
        self.maps = []

    def road_map(self, latitude, longitude, zoom):
        self.maps.append(("road", zoom))
        return Image.new("RGB", (1280, 1280), (240, 240, 240))

    def street_address(self, latitude, longitude):
        return "Rua Sintetica 4800"


class Aerial:
    def __init__(self, covered=True):
        self.covered = covered
        self.photos = []

    def photo(self, latitude, longitude, zoom):
        self.photos.append(zoom)
        return Image.effect_noise((1280, 1280), 60).convert("RGB") if self.covered else None


def reader(gateway):
    return GatewayReader("https://gateway.example/v1", "synthetic-key", session=gateway)


class StreetAgentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.target = agent.Target("c0001", LATITUDE, LONGITUDE)

    def tearDown(self):
        self.temporary.cleanup()

    def work(self, gateway, street_view=None, aerial=None, folder="out", **options):
        self.street_view = street_view or StreetView()
        self.maps = Maps()
        self.aerial = aerial or Aerial()
        self.store = agent.Store(self.root / folder)
        return agent.work_record(
            self.target,
            reader=reader(gateway),
            street_view=self.street_view,
            maps=self.maps,
            aerial=self.aerial,
            store=self.store,
            **options,
        )

    def blind_sheet(self, path):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "rows"
        sheet.append(agent.SHEET_COLUMNS)
        sheet.append(["c0007", "open map", "4807", "sure", "other", "no", "a private note"])
        sheet.cell(
            row=2, column=2
        ).hyperlink = f"https://www.google.com/maps/search/?api=1&query={LATITUDE},{LONGITUDE}"
        workbook.save(path)

    def test_a_blind_sheet_gives_only_ids_and_pins(self):
        self.blind_sheet(self.root / "sheet.xlsx")

        targets = agent.read_targets(self.root / "sheet.xlsx")

        self.assertEqual(targets, [agent.Target("c0007", LATITUDE, LONGITUDE)])

    def test_a_workbook_gives_the_case_ids_the_scorer_uses(self):
        rows = [("4801", LATITUDE, LONGITUDE), ("4803", LATITUDE + 0.001, LONGITUDE)]
        columns = ["NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE"]
        pd.DataFrame(rows, columns=columns).to_excel(self.root / "dev.xlsx", index=False)

        targets = agent.read_targets(self.root / "dev.xlsx")

        self.assertEqual([target.case for target in targets], ["c0001", "c0002"])

    def test_map_pixels_and_coordinates_convert_both_ways(self):
        centre = (LATITUDE, LONGITUDE)
        self.assertEqual(agent.to_pixel(*centre, centre, 20), (640, 640))

        point = agent.from_pixel(900, 300, centre, 20)
        x, y = agent.to_pixel(*point, centre, 20)

        self.assertAlmostEqual(x, 900, places=4)
        self.assertAlmostEqual(y, 300, places=4)
        self.assertGreater(point[0], LATITUDE)  # up is north
        self.assertGreater(point[1], LONGITUDE)  # right is east

    def test_the_model_chooses_views_and_answers(self):
        gateway = Gateway(
            step(),
            step(panorama="b", aim="map_point", map_x=1000, map_y=500, fov=5, pitch=80),
            answer("4807"),
        )

        result, views = self.work(gateway, geocode=True)

        self.assertEqual((result["number"], result["sure"]), ("4807", "sure"))
        self.assertEqual(len(views), 2)
        self.assertEqual((views[1]["panorama"], views[1]["fov"], views[1]["pitch"]), ("B", 15, 45))
        self.assertEqual(self.maps.maps, [("road", 20)])
        self.assertEqual(self.aerial.photos, [19, 20])
        self.assertEqual(len(self.street_view.images), 2)
        self.assertEqual(self.store.ledger["street_view_images"], 2)
        self.assertEqual(self.store.ledger["google_road_maps"], 1)
        self.assertEqual(self.store.ledger["aerial_maps"], 2)
        self.assertEqual(self.store.ledger["views_taken"], 2)
        images = [
            part
            for message in gateway.requests[0]["messages"]
            for part in (message["content"] if isinstance(message["content"], list) else [])
            if part["type"] == "image_url"
        ]
        self.assertEqual(len(images), 3)
        self.assertEqual(self.store.ledger["gateway_calls"], 3)
        self.assertEqual(self.store.ledger["gateway_input_tokens"], 300)
        texts = gateway.texts()
        self.assertIn("Rua Sintetica 4800", texts)
        for coordinate in ("41.0", "40.9", "-8.0", "-7.9"):
            self.assertNotIn(coordinate, texts)

    def test_a_point_in_a_view_gives_its_direction(self):
        for view, expected, delta in (
            ((278, 5, 60, 500, 500), (278.0, 5.0), 0.01),
            ((278, 0, 60, 1000, 500), (308.0, 0.0), 0.01),
            ((350, 0, 60, 1000, 500), (20.0, 0.0), 0.01),
            ((90, 0, 60, 500, 0), (90.0, 30.0), 0.01),
            ((90, 5, 60, 500, 1000), (90.0, -25.0), 0.01),
            ((344, 5, 60, 270, 590), (329.2, -0.9), 0.05),
        ):
            with self.subTest(view=view):
                heading, pitch = agent.direction_of_point(*view)

                self.assertAlmostEqual(heading, expected[0], delta=delta)
                self.assertAlmostEqual(pitch, expected[1], delta=delta)

    def test_the_model_zooms_on_a_point_of_an_earlier_view(self):
        gateway = Gateway(
            step(panorama="B", aim="heading", heading=100, pitch=0, fov=60),
            step(aim="view_point", view=1, view_x=1000, view_y=500, fov=20, panorama="A"),
            answer("4807"),
        )

        _, views = self.work(gateway)

        first, second = self.street_view.images
        self.assertEqual(second, (first[0], 130, 0, 20))  # panorama B again, not A
        self.assertEqual((views[0]["aim"], views[0]["from_view"]), ("heading", 0))
        self.assertEqual(views[1]["panorama"], "B")
        self.assertEqual((views[1]["aim"], views[1]["from_view"]), ("view_point", 1))
        self.assertIn("use aim view_point with view 2.", gateway.texts())

    def test_a_view_is_shown_at_the_size_of_the_scale_points_use(self):
        gateway = Gateway(step(), answer("4807"))

        self.work(gateway)

        self.assertEqual(agent.VIEW_SIDE, 1000)  # a pixel of the picture is one unit
        self.assertEqual(view_pictures(gateway), [(1000, 1000)])
        self.assertIn("1000 by 1000 pixels", gateway.texts().split("View 1 of")[1])
        stored = {Image.open(path).size for path in (self.root / "out" / "images").rglob("*.png")}
        self.assertEqual(stored, {(1280, 1280), (64, 64)})  # kept as fetched

    def test_the_instruction_says_what_to_give_when_nothing_was_read(self):
        self.assertIn("1000 by 1000 pixels", agent.INSTRUCTION)
        self.assertIn("with read_in_view 0", agent.INSTRUCTION)

    def test_a_point_in_a_view_that_does_not_exist_fetches_nothing(self):
        for name, point, message in (
            ("view", {"view": 3, "view_x": 500}, "There is no view with that number."),
            ("point", {"view": 1, "view_x": 1200}, "Give view_x and view_y from 0 to 1000."),
        ):
            with self.subTest(name):
                gateway = Gateway(
                    step(), step(aim="view_point", view_y=500, **point), answer("4807")
                )

                _, views = self.work(gateway, folder=name)

                self.assertEqual(self.store.ledger["invalid_steps"], 1)
                self.assertEqual(len(views), 1)
                self.assertEqual(len(self.street_view.images), 1)
                self.assertIn(message, gateway.texts())

    def test_the_instruction_names_every_field_of_a_step(self):
        for name in agent.STEP_SCHEMA["properties"]:
            with self.subTest(name):
                self.assertIn(name, agent.INSTRUCTION)

    def test_a_number_nobody_read_is_a_guess(self):
        result, views = self.work(Gateway(step(), answer("4807", read_in_view=0)))

        self.assertEqual(len(views), 1)
        self.assertEqual(result["sure"], "guess")
        self.assertEqual(result["evidence"], "nothing")
        self.assertEqual(result["model_sure"], "sure")

    def test_a_number_read_with_doubt_does_not_count_by_itself(self):
        for said, expected in (
            ("sure", ("read", "sure")),
            ("fairly", ("read_doubtful", "guess")),
            ("guess", ("read_doubtful", "guess")),
            ("none", ("read_doubtful", "guess")),
        ):
            with self.subTest(said):
                gateway = Gateway(step(), answer("4807", said))

                result, _ = self.work(gateway, folder=said)

                self.assertEqual((result["evidence"], result["sure"]), expected)
                self.assertEqual(result["model_sure"], said)
                self.assertEqual(len(gateway.requests), 2)  # a read is not pushed back

    def test_a_number_read_with_doubt_does_not_count_with_a_label_and_a_second_source(self):
        near = register_point("4807", 10.0)
        for name, register, said, expected in (
            ("both", Register(near), {"map_label": "yes"}, ("read_confirmed", "guess")),
            ("label-only", Register(), {"map_label": "yes"}, ("read_doubtful", "guess")),
            ("register-only", Register(near), {}, ("read_doubtful", "guess")),
            (
                "neighbours",
                Register(),
                {"map_label": "yes", "neighbours_read": "yes"},
                ("read_confirmed", "guess"),
            ),
        ):
            with self.subTest(name):
                gateway = Gateway(step(), answer("4807", "fairly", **said))

                result, _ = self.work(gateway, folder=name, address_points=register)

                self.assertEqual((result["evidence"], result["sure"]), expected)

    def test_a_view_number_that_does_not_exist_is_not_a_read(self):
        result, views = self.work(Gateway(step(), answer("4807", read_in_view=5)))

        self.assertEqual(len(views), 1)
        self.assertEqual((result["evidence"], result["sure"]), ("nothing", "guess"))

    def test_a_view_without_a_picture_is_not_a_read(self):
        for cited, expected in ((1, ("nothing", "guess")), (2, ("read", "sure"))):
            with self.subTest(cited=cited):
                gateway = Gateway(
                    step(), step(aim="heading", heading=10), answer("4807", read_in_view=cited)
                )

                result, views = self.work(gateway, FirstImageMissing(), folder=f"cited-{cited}")

                self.assertEqual([view["shown"] for view in views], [False, True])
                self.assertEqual((result["evidence"], result["sure"]), expected)

    def test_a_close_view_without_a_picture_is_not_a_close_look(self):
        gateway = Gateway(
            step(fov=20),
            step(aim="heading", heading=10, fov=20),
            step(aim="heading", heading=20, fov=20),
            answer("none"),
        )

        _, views = self.work(gateway, NoImages())

        self.assertEqual(len(views), 3)
        self.assertEqual(self.store.ledger["pushbacks"], 1)
        self.assertEqual(len(gateway.requests), 5)

    def test_an_unusable_aim_is_answered_with_every_aim(self):
        result, _ = self.work(Gateway(step(aim="none"), answer("none")))

        reply = result["steps"][0]["outcome"]
        for aim in ("pin", "view_point", "map_point", "heading"):
            with self.subTest(aim):
                self.assertIn(aim, reply)

    def test_a_map_label_counts_only_with_a_second_source(self):
        near, far = register_point("4807", 10.0), register_point("4807", 20.0)
        for name, register, said, expected in (
            ("register", Register(near), {"map_label": "yes"}, ("fairly", "label_confirmed")),
            ("far", Register(far), {"map_label": "yes"}, ("guess", "label")),
            (
                "neighbours",
                Register(),
                {"map_label": "yes", "neighbours_read": "yes"},
                ("fairly", "label_confirmed"),
            ),
            ("no-label", Register(near), {}, ("guess", "register")),
        ):
            with self.subTest(name):
                gateway = Gateway(answer("4807", read_in_view=0, **said))

                result, _ = self.work(gateway, folder=name, address_points=register)

                self.assertEqual((result["sure"], result["evidence"]), expected)

    def test_the_record_keeps_every_step_and_the_panoramas(self):
        gateway = Gateway(step(reasoning="a synthetic first look"), answer("4807"))

        result, _ = self.work(gateway)

        self.assertEqual([kept["outcome"] for kept in result["steps"]], ["view 1", "answer"])
        self.assertEqual(result["steps"][0]["reasoning"], "a synthetic first look")
        self.assertEqual(set(result["steps"][0]), {*agent.STEP_SCHEMA["properties"], "outcome"})
        self.assertEqual([kept["letter"] for kept in result["panoramas"]], ["A", "B"])
        for kept in result["panoramas"]:
            self.assertEqual(set(kept), {"letter", "distance_m", "heading_to_pin", "date"})
            self.assertEqual((kept["distance_m"], kept["date"]), (10, "2024-05"))

    def test_the_record_keeps_a_failed_step_and_a_push(self):
        result, _ = self.work(Gateway(step(panorama="Z"), answer("none")))

        self.assertEqual(
            [kept["outcome"] for kept in result["steps"]],
            ["There is no panorama with that letter.", "pushback", "answer"],
        )

    def test_a_record_without_an_answer_keeps_its_steps(self):
        class Declining(Gateway):
            def post(self, url, json=None, **kwargs):
                if not self.requests:
                    return super().post(url, json=json, **kwargs)
                return Response({"choices": [{"message": {"refusal": "synthetic"}}], "usage": {}})

        no_views_left = "No views are left. Reply with action answer."
        for name, gateway, outcomes in (
            ("declined", Declining(step()), ["view 1"]),
            ("out-of-turns", Gateway(step()), ["view 1", *[no_views_left] * 4]),
        ):
            with self.subTest(name):
                result, _ = self.work(gateway, folder=name, max_views=1)

                self.assertEqual((result["number"], result["evidence"]), ("?", ""))
                self.assertEqual(result["model_sure"], "")
                self.assertEqual([kept["outcome"] for kept in result["steps"]], outcomes)
                self.assertEqual(len(result["panoramas"]), 2)

    def test_the_ledger_splits_input_tokens_by_cache_use(self):
        usages = [
            {"prompt_tokens": 1000, "completion_tokens": 10, "cache_creation_input_tokens": 990},
            {
                "prompt_tokens": 1500,
                "completion_tokens": 10,
                "cache_read_input_tokens": 990,
                "cache_creation_input_tokens": 500,
            },
            {"prompt_tokens": 100, "completion_tokens": 10},  # a call that reports no cache
        ]
        gateway = Gateway(step(), step(), answer("4807"), usages=usages)

        self.work(gateway)

        ledger = self.store.ledger
        self.assertEqual(ledger["gateway_calls"], 3)
        self.assertEqual(ledger["gateway_input_tokens"], 2600)  # gross, what the cap counts
        self.assertEqual(ledger["gateway_cache_read_tokens"], 990)
        self.assertEqual(ledger["gateway_cache_written_tokens"], 1490)
        self.assertEqual(ledger["gateway_uncached_input_tokens"], 120)
        self.assertEqual(
            ledger["gateway_cache_read_tokens"]
            + ledger["gateway_cache_written_tokens"]
            + ledger["gateway_uncached_input_tokens"],
            ledger["gateway_input_tokens"],
        )
        saved = json.loads((self.root / "out" / "ledger.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["gateway_cache_read_tokens"], 990)

    def test_a_cache_report_larger_than_the_prompt_leaves_no_negative_uncached(self):
        usage = {
            "prompt_tokens": 100,
            "cache_read_input_tokens": 80,
            "cache_creation_input_tokens": 80,
        }

        self.work(Gateway(answer("4807"), usages=[usage] * 5))

        self.assertEqual(self.store.ledger["gateway_uncached_input_tokens"], 0)

    def test_the_summary_shows_the_cache_split_when_the_ledger_has_it(self):
        store = agent.Store(self.root / "out")
        store.add(
            gateway_input_tokens=10_000,
            gateway_cache_read_tokens=6_000,
            gateway_cache_written_tokens=3_000,
            gateway_uncached_input_tokens=1_000,
        )

        summary = agent.run_summary([self.target], {}, store)

        self.assertEqual(
            summary["input_tokens_by_cache"],
            {
                "gross": 10_000,
                "read_from_cache": 6_000,
                "written_to_cache": 3_000,
                "uncached": 1_000,
                "not_split": 0,
                "read_share": 0.6,
            },
        )

    def test_the_summary_says_how_much_of_a_folder_has_no_split(self):
        store = agent.Store(self.root / "out")
        store.add(gateway_input_tokens=10_000)  # calls of an earlier run
        store.add(
            gateway_input_tokens=4_000,
            gateway_cache_read_tokens=2_000,
            gateway_cache_written_tokens=1_000,
            gateway_uncached_input_tokens=1_000,
        )

        by_cache = agent.run_summary([self.target], {}, store)["input_tokens_by_cache"]

        self.assertEqual((by_cache["gross"], by_cache["not_split"]), (14_000, 10_000))
        self.assertEqual(by_cache["read_share"], 0.5)

    def test_the_summary_has_no_cache_split_for_a_run_before_it_was_kept(self):
        store = agent.Store(self.root / "out")
        store.add(gateway_calls=3, gateway_input_tokens=300)

        summary = agent.run_summary([self.target], {}, store)

        self.assertNotIn("input_tokens_by_cache", summary)
        self.assertEqual(summary["paid_requests"]["gateway_input_tokens"], 300)

    def ticking_clock(self):
        """A clock that moves one second at every reading, so that each timed request
        measures exactly one second."""
        ticks = itertools.count()
        return mock.patch.object(agent, "_monotonic", side_effect=lambda: float(next(ticks)))

    def test_the_ledger_keeps_the_time_spent_waiting_for_each_service(self):
        gateway = Gateway(
            step(),
            step(panorama="b", aim="map_point", map_x=1000, map_y=500, fov=5, pitch=80),
            answer("4807"),
        )

        with self.ticking_clock():
            self.work(gateway, geocode=True)

        ledger = self.store.ledger
        self.assertEqual(ledger["gateway_calls"], 3)
        self.assertEqual(ledger["gateway_wait_ms"], 3000)
        self.assertEqual(ledger["street_view_images"], 2)
        self.assertEqual(ledger["street_view_images_wait_ms"], 2000)
        self.assertEqual(ledger["google_road_maps_wait_ms"], 1000)
        self.assertEqual(ledger["aerial_maps_wait_ms"], 2000)

    def test_a_request_that_fails_still_counts_its_wait_and_a_held_picture_none(self):
        store = agent.Store(self.root / "out")

        def failing():
            raise agent.AgentError("aerial photographs: ConnectionError")

        with self.ticking_clock(), self.assertRaises(agent.AgentError):
            store.image("c0001", "aerial|20", "aerial_maps", failing)

        self.assertEqual(store.ledger["aerial_maps"], 1)
        self.assertEqual(store.ledger["aerial_maps_wait_ms"], 1000)
        picture = Image.new("RGB", (4, 4))
        store.image("c0001", "road|20", "google_road_maps", lambda: picture)
        with self.ticking_clock():
            store.image("c0001", "road|20", "google_road_maps", failing)  # held: not fetched
        self.assertEqual(store.ledger["google_road_maps"], 1)

    def test_the_summary_gives_the_mean_wait_of_each_service_that_was_timed(self):
        store = agent.Store(self.root / "out")
        store.add(
            gateway_calls=4,
            gateway_wait_ms=10_000,
            street_view_images=10,
            street_view_images_wait_ms=5_000,
            google_road_maps=3,
            aerial_maps=0,
            aerial_maps_wait_ms=0,
        )

        summary = agent.run_summary([self.target], {}, store)

        self.assertEqual(summary["mean_wait_ms_per_request"], {"gateway": 2500, "street_view": 500})

    def test_a_run_before_the_waits_were_kept_has_no_mean_wait(self):
        store = agent.Store(self.root / "out")
        store.add(gateway_calls=3, gateway_input_tokens=300, street_view_images=5)

        summary = agent.run_summary([self.target], {}, store)

        self.assertNotIn("mean_wait_ms_per_request", summary)

    def test_the_summary_reads_case_files_of_earlier_runs(self):
        held = {"number": "4801", "sure": "sure", "views": [{"fov": 20}, {"fov": 60}]}

        summary = agent.run_summary([self.target], {"c0001": held}, agent.Store(self.root / "out"))

        self.assertEqual(summary["numbers_by_evidence"], {"not_recorded": 1})
        self.assertEqual(summary["views_by_aim"], {"not_recorded": 2})
        self.assertEqual(summary["close_views"], 1)

    def test_an_early_none_is_pushed_back_once(self):
        gateway = Gateway(answer("none"))

        result, _ = self.work(gateway)

        self.assertEqual(result["number"], "none")
        self.assertEqual(len(gateway.requests), 2)
        self.assertEqual(self.store.ledger["pushbacks"], 1)
        self.assertNotIn("invalid_steps", self.store.ledger)
        self.assertIn("Before you answer", gateway.texts())
        self.assertIn(f"and {agent.MAX_VIEWS} views are left", gateway.texts())

    def test_a_read_number_is_not_pushed_back(self):
        gateway = Gateway(step(), answer("4807"))

        self.work(gateway)

        self.assertEqual(len(gateway.requests), 2)
        self.assertNotIn("pushbacks", self.store.ledger)

    def test_three_close_views_are_enough_to_give_up(self):
        gateway = Gateway(
            step(fov=20),
            step(aim="heading", heading=10, fov=20),
            step(aim="heading", heading=20, fov=20),
            answer("none"),
        )

        _, views = self.work(gateway)

        self.assertEqual(len(views), 3)
        self.assertEqual(len(gateway.requests), 4)
        self.assertNotIn("pushbacks", self.store.ledger)

    def test_without_views_left_nothing_is_pushed_back(self):
        gateway = Gateway(step(), answer("none"))

        self.work(gateway, max_views=1)

        self.assertEqual(len(gateway.requests), 2)
        self.assertNotIn("pushbacks", self.store.ledger)

    def test_without_panoramas_nothing_is_pushed_back(self):
        gateway = Gateway(answer("?"))

        result, _ = self.work(gateway, NoStreetView())

        self.assertEqual(result["number"], "?")
        self.assertEqual(len(gateway.requests), 1)
        self.assertNotIn("pushbacks", self.store.ledger)

    def test_an_image_the_gateway_refuses_is_dropped_and_the_record_goes_on(self):
        class Refusing(Gateway):
            def post(self, url, json=None, **kwargs):
                if len(self.requests) == 1:
                    self.requests.append(_copy(json))
                    return Response({"error": {"type": "invalid_request_error"}}, 400)
                return super().post(url, json=json, **kwargs)

        gateway = Refusing(step(), answer("4807"))

        result, views = self.work(gateway)

        self.assertEqual(result["number"], "4807")
        self.assertFalse(views[0]["shown"])
        self.assertEqual((result["evidence"], result["sure"]), ("nothing", "guess"))
        self.assertEqual(self.store.ledger["images_refused_by_gateway"], 1)
        self.assertIn("could not be shown", gateway.texts())

    def test_a_restart_does_not_pay_for_the_same_images_again(self):
        self.work(Gateway(step(), answer("4807")))
        self.work(Gateway(step(), answer("4807")))

        self.assertEqual(self.street_view.images, [])
        self.assertEqual(self.maps.maps, [])
        self.assertEqual(self.aerial.photos, [])
        self.assertEqual(self.store.ledger["street_view_images"], 1)

    def test_without_an_aerial_photograph_the_model_is_told_so(self):
        gateway = Gateway(answer("none"))

        self.work(gateway, aerial=Aerial(covered=False))

        self.assertIn("no aerial photograph", gateway.texts())
        self.assertIn("Google road map", gateway.texts())

    def test_the_view_budget_ends_a_record_without_an_answer(self):
        gateway = Gateway(step(), step(aim="heading", heading=10))

        result, views = self.work(gateway, max_views=1)

        self.assertEqual((result["number"], result["sure"]), ("?", ""))
        self.assertEqual(len(views), 1)
        self.assertEqual(len(self.street_view.images), 1)

    def test_an_unknown_panorama_fetches_nothing(self):
        result, views = self.work(Gateway(step(panorama="Z"), answer("none")))

        self.assertEqual(result["number"], "none")
        self.assertEqual(result["sure"], "")
        self.assertEqual(views, [])
        self.assertEqual(self.street_view.images, [])

    def test_a_failing_metadata_key_stops_instead_of_looking_empty(self):
        with self.assertRaises(agent.AgentError):
            self.work(Gateway(answer("1")), StreetView(fallback=True))

    def test_the_input_token_cap_stops_the_run(self):
        with self.assertRaises(agent.AgentError):
            self.work(Gateway(step()), max_input_tokens=150)

    def run_main(self, *arguments):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                code = agent.main([str(argument) for argument in arguments])
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), errors.getvalue()

    def dev_workbook(self):
        rows = [("4801", LATITUDE, LONGITUDE), ("4803", LATITUDE, LONGITUDE)]
        columns = ["NOME_COMPLETO_PORTA", "LATITUDE", "LONGITUDE"]
        pd.DataFrame(rows, columns=columns).to_excel(self.root / "dev.xlsx", index=False)
        return self.root / "dev.xlsx"

    def test_without_confirmation_nothing_is_created_or_requested(self):
        refuse = mock.Mock(side_effect=AssertionError("a client was created"))
        with (
            mock.patch.object(agent, "_google", refuse),
            mock.patch.object(agent, "GatewayReader", refuse),
            mock.patch.object(agent, "Config", refuse),
        ):
            for command in ("run", "probe"):
                code, output, errors = self.run_main(
                    command, self.dev_workbook(), "--output", self.root / "out"
                )
                self.assertEqual(code, 0, errors)
                self.assertTrue(json.loads(output)["confirmation_required"])
        self.assertFalse((self.root / "out").exists())

    def test_the_output_must_be_outside_the_repository(self):
        inside = BLIND_TEST.parent.parent / "data" / "h2"

        code, _, errors = self.run_main("run", self.dev_workbook(), "--output", inside)

        self.assertEqual(code, 2)
        self.assertIn("outside the repository", errors)

    def confirmed_run(self, gateway, *extra):
        config = mock.Mock(
            ai_gateway_base_url="https://gateway.example/v1",
            ai_gateway_api_key="synthetic-key",
            ai_gateway_model="synthetic-model",
            ai_gateway_ca_file="",
        )

        def build(*args, **kwargs):
            return GatewayReader(*args, session=gateway, **kwargs)

        with (
            mock.patch.object(agent, "Config", return_value=config),
            mock.patch.object(agent, "_google", return_value=(StreetView(), Maps(), Aerial())),
            mock.patch.object(agent, "GatewayReader", side_effect=build),
        ):
            return self.run_main(
                "run",
                self.dev_workbook(),
                "--output",
                self.root / "out",
                "--confirm-spend",
                *extra,
            )

    def test_a_run_writes_a_sheet_the_blind_test_scorer_reads(self):
        code, output, errors = self.confirmed_run(
            Gateway(step(), answer("4801"), step(), answer("=1+1", "fairly"))
        )

        self.assertEqual(code, 0, errors)
        self.assertNotIn("4801", output)
        self.assertNotIn("=1+1", output)
        summary = json.loads(output[output.index("{") :])
        self.assertEqual(summary["records_done"], 2)
        self.assertEqual(summary["numbers_by_evidence"], {"read": 1, "read_doubtful": 1})
        self.assertEqual(summary["views_by_aim"], {"pin": 2})
        self.assertEqual(summary["close_views"], 0)
        sheet = load_workbook(self.root / "out" / "answers.xlsx")["rows"]
        self.assertEqual(sheet["C3"].data_type, "s")  # never a formula
        scorer = blind_test()
        score = scorer.score(
            pd.read_excel(self.root / "dev.xlsx"),
            scorer.read_sheet(self.root / "out" / "answers.xlsx"),
        )
        self.assertEqual(score["confident_answers"]["agree"], 1)
        self.assertEqual(score["h2_bar"]["answered_share"], 0.5)

    def test_the_sheet_carries_the_evidence(self):
        code, _, errors = self.confirmed_run(
            Gateway(step(), answer("4801"), step(), answer("4803"))
        )

        self.assertEqual(code, 0, errors)
        sheet = load_workbook(self.root / "out" / "answers.xlsx")["rows"]
        self.assertEqual([sheet["H1"].value, sheet["H2"].value], ["EVIDENCE", "read"])

    def test_a_stop_file_ends_the_run_before_the_next_record(self):
        class Stopping(Gateway):
            """Asks for a stop while the first record is being worked."""

            def post(self, url, json=None, **kwargs):
                (root / "out" / agent.STOP_FILE).write_text("", encoding="utf-8")
                return super().post(url, json=json, **kwargs)

        root = self.root
        gateway = Stopping(answer("4801"))

        code, output, errors = self.confirmed_run(gateway)

        self.assertEqual(code, 0, errors)  # a stop that was asked for is not a failure
        summary = json.loads(output[output.index("{") :])
        self.assertEqual(summary["records_done"], 1)  # the record under way was finished
        self.assertTrue(summary["stopped_on_request"])
        self.assertNotIn("stopped", summary)

    def test_a_stop_file_found_at_the_start_works_no_record(self):
        (self.root / "out").mkdir()
        (self.root / "out" / agent.STOP_FILE).write_text("", encoding="utf-8")
        gateway = Gateway(answer("4801"))

        code, output, errors = self.confirmed_run(gateway)

        self.assertEqual(code, 0, errors)
        self.assertEqual(gateway.requests, [])
        self.assertEqual(json.loads(output[output.index("{") :])["records_done"], 0)

    def test_without_a_stop_file_the_run_does_not_say_it_stopped(self):
        code, output, errors = self.confirmed_run(Gateway(answer("4801")))

        self.assertEqual(code, 0, errors)
        self.assertNotIn("stopped_on_request", json.loads(output[output.index("{") :]))

    def test_a_folder_does_not_mix_settings(self):
        self.confirmed_run(Gateway(answer("4801")))

        code, _, errors = self.confirmed_run(Gateway(answer("4801")), "--reasoning-effort", "low")

        self.assertEqual(code, 2)
        self.assertIn("other settings", errors)

    def test_a_folder_does_not_mix_the_rules_of_the_loop(self):
        self.confirmed_run(Gateway(answer("4801")))
        code, _, errors = self.confirmed_run(Gateway(answer("4801")))
        self.assertEqual(code, 0, errors)

        for name, value in (
            ("CLOSE_FOV", 20),
            ("MIN_CLOSE_VIEWS", 2),
            ("REGISTER_AGREE_M", 10.0),
            ("PUSHBACK", "Look again; {left} views are left."),
            ("VIEW_SIDE", 800),
            ("WEIGH_RULE", 1),
        ):
            with self.subTest(name), mock.patch.object(agent, name, value):
                code, _, errors = self.confirmed_run(Gateway(answer("4801")))

                self.assertEqual(code, 2)
                self.assertIn("other settings", errors)

    def test_the_h2_bar_needs_both_shares(self):
        bar = blind_test().h2_bar

        self.assertTrue(bar(50, 25, 6)["passes"])
        self.assertFalse(bar(50, 24, 0)["passes"])
        self.assertFalse(bar(50, 28, 8)["passes"])
        self.assertFalse(bar(50, 0, 0)["passes"])

    def test_compare_counts_agreement_between_two_sheets(self):
        for name, answers in (
            ("person.xlsx", ["12", "12A", "7", "?"]),
            ("model.xlsx", ["12", "12B", "?", "5"]),
        ):
            targets = [agent.Target(f"c{i:04d}", LATITUDE, LONGITUDE) for i in range(4)]
            held = {
                target.case: {
                    "number": number,
                    "sure": "" if number == "?" else "sure",
                    "decided_by": "",
                    "pin_misplaced": "",
                    "note": "",
                }
                for target, number in zip(targets, answers)
            }
            agent.write_answers(self.root / name, targets, held)

        counts = agent.compare(self.root / "person.xlsx", self.root / "model.xlsx")

        self.assertEqual(counts["rows_in_both"], 4)
        self.assertEqual(counts["both_same"], 1)
        self.assertEqual(counts["both_differ_in_suffix_only"], 1)
        self.assertEqual(counts["person_only"], 1)
        self.assertEqual(counts["model_only"], 1)


class AerialPhotosTests(unittest.TestCase):
    def reply(self, image):
        buffer = BytesIO()
        image.save(buffer, format="JPEG")
        return Response(None, headers={"content-type": "image/jpeg"}, content=buffer.getvalue())

    def test_the_frame_matches_the_road_map_and_a_blank_answer_is_no_photo(self):
        session = mock.Mock()
        session.get.return_value = self.reply(Image.new("RGB", (1280, 1280), "white"))
        photos = agent.AerialPhotos(session=session)

        self.assertIsNone(photos.photo(LATITUDE, LONGITUDE, 20))

        params = session.get.call_args.kwargs["params"]
        west, south, east, north = (float(value) for value in params["bbox"].split(","))
        self.assertEqual(params["crs"], "EPSG:3857")
        self.assertAlmostEqual((west + east) / 2, LONGITUDE * 20037508.342789244 / 180, places=3)
        # A Web Mercator map pixel at zoom 20 is 0.1493 m; the frame is 640 of them.
        self.assertAlmostEqual(east - west, 640 * 0.14929107, places=2)
        self.assertAlmostEqual(north - south, east - west, places=6)

    def test_a_photograph_is_returned(self):
        session = mock.Mock()
        session.get.return_value = self.reply(Image.effect_noise((1280, 1280), 60).convert("RGB"))

        photo = agent.AerialPhotos(session=session).photo(LATITUDE, LONGITUDE, 20)

        self.assertEqual(photo.size, (1280, 1280))

    def test_errors_do_not_name_the_place(self):
        session = mock.Mock()
        session.get.side_effect = requests.ConnectionError("bbox=-890555,5009377")

        with self.assertRaises(agent.AgentError) as caught:
            agent.AerialPhotos(session=session).photo(LATITUDE, LONGITUDE, 20)

        self.assertNotIn("5009377", str(caught.exception))


class GoogleMapsTests(unittest.TestCase):
    def maps(self, session):
        return agent.GoogleMaps("synthetic-key", session=session)

    def test_errors_name_neither_the_key_nor_the_address_requested(self):
        session = mock.Mock()
        session.get.side_effect = requests.ConnectionError("https://x?key=synthetic-key&41.0")

        with self.assertRaises(agent.AgentError) as caught:
            self.maps(session).road_map(LATITUDE, LONGITUDE, 20)

        self.assertNotIn("synthetic-key", str(caught.exception))
        self.assertNotIn("41.0", str(caught.exception))

    def test_a_street_number_comes_from_the_first_result_that_has_one(self):
        results = [
            {"address_components": [{"types": ["route"], "long_name": "Rua A"}]},
            {
                "address_components": [
                    {"types": ["route"], "long_name": "Rua B"},
                    {"types": ["street_number"], "long_name": "4800"},
                ]
            },
        ]
        session = mock.Mock()
        session.get.return_value = Response({"status": "OK", "results": results})

        self.assertEqual(self.maps(session).street_address(LATITUDE, LONGITUDE), "Rua B 4800")

    def test_a_refused_geocoding_request_is_an_error(self):
        session = mock.Mock()
        session.get.return_value = Response({"status": "REQUEST_DENIED"})

        with self.assertRaisesRegex(agent.AgentError, "REQUEST_DENIED"):
            self.maps(session).street_address(LATITUDE, LONGITUDE)


class MapRetryTests(unittest.TestCase):
    """A dropped connection or a busy map service must not end a run of days."""

    def test_the_default_sessions_retry_transient_failures(self):
        for name, session in (
            ("road maps", agent.GoogleMaps("synthetic-key")._session),
            ("aerial photographs", agent.AerialPhotos()._session),
        ):
            with self.subTest(name):
                for url in ("https://maps.example/x", "http://maps.example/x"):
                    retry = session.get_adapter(url).max_retries
                    self.assertEqual(retry.total, 5)
                    self.assertEqual(retry.connect, 2)
                    self.assertIn(503, retry.status_forcelist)
                    self.assertIn(429, retry.status_forcelist)
                    self.assertFalse(retry.raise_on_status)  # the last answer reaches our check

    def serve(self, statuses):
        """A loopback server answering with the given statuses, then 200 with a picture."""
        picture = BytesIO()
        Image.new("RGB", (8, 8), "white").save(picture, format="PNG")
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path.split("?")[0])
                status = statuses.pop(0) if statuses else 200
                body = picture.getvalue() if status == 200 else b""
                self.send_response(status)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/map", seen

    def test_a_busy_service_is_tried_again_and_the_map_arrives(self):
        url, seen = self.serve([503, 429])
        with (
            mock.patch.object(agent, "MAP_RETRY_BACKOFF_S", 0),
            mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}),
            mock.patch.object(agent.GoogleMaps, "STATIC_URL", url),
        ):
            image = agent.GoogleMaps("synthetic-key").road_map(LATITUDE, LONGITUDE, 20)

        self.assertEqual(image.size, (8, 8))
        self.assertEqual(len(seen), 3)

    def test_a_service_that_stays_down_still_ends_in_a_plain_error(self):
        url, seen = self.serve([503] * 20)
        with (
            mock.patch.object(agent, "MAP_RETRY_BACKOFF_S", 0),
            mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}),
            mock.patch.object(agent.GoogleMaps, "STATIC_URL", url),
        ):
            with self.assertRaisesRegex(agent.AgentError, "HTTP 503"):
                agent.GoogleMaps("synthetic-key").road_map(LATITUDE, LONGITUDE, 20)

        self.assertEqual(len(seen), 6)  # the first try and five more


if __name__ == "__main__":
    unittest.main()
