import importlib.util
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from unittest import mock

import pandas as pd
import requests
from openpyxl import Workbook, load_workbook
from PIL import Image

from door_number_detector.core import street_agent as agent
from door_number_detector.core.google_street_view import CameraPosition, StreetViewFetcher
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
        "heading": 0,
        "pitch": 0,
        "fov": 40,
        "number": "",
        "sure": "none",
        "decided_by": "none",
        "pin_misplaced": "none",
    }
    return {**base, **fields}


def answer(number, sure="sure"):
    return step(
        "answer",
        number=number,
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

    def __init__(self, *steps):
        self.steps = list(steps)
        self.requests = []

    def post(self, url, json=None, **kwargs):
        self.requests.append(_copy(json))
        reply = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        return Response(
            {
                "choices": [{"message": {"content": _dumps(reply)}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
            }
        )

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


def _dumps(value):
    return json.dumps(value)


def _copy(value):
    return json.loads(json.dumps(value))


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

    def work(self, gateway, street_view=None, aerial=None, **options):
        self.street_view = street_view or StreetView()
        self.maps = Maps()
        self.aerial = aerial or Aerial()
        self.store = agent.Store(self.root / "out")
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
        self.assertEqual((views[1]["panorama"], views[1]["fov"], views[1]["pitch"]), ("B", 15, 30))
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

    def test_an_image_the_gateway_refuses_is_dropped_and_the_record_goes_on(self):
        class Refusing(Gateway):
            def post(self, url, json=None, **kwargs):
                if len(self.requests) == 1:
                    self.requests.append(_copy(json))
                    return Response({"error": {"type": "invalid_request_error"}}, 400)
                return super().post(url, json=json, **kwargs)

        gateway = Refusing(step(), answer("4807"))

        result, _ = self.work(gateway)

        self.assertEqual(result["number"], "4807")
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
        code, output, errors = self.confirmed_run(Gateway(answer("4801"), answer("=1+1", "fairly")))

        self.assertEqual(code, 0, errors)
        self.assertNotIn("4801", output)
        summary = json.loads(output[output.index("{") :])
        self.assertEqual(summary["records_done"], 2)
        sheet = load_workbook(self.root / "out" / "answers.xlsx")["rows"]
        self.assertEqual(sheet["C3"].data_type, "s")  # never a formula
        scorer = blind_test()
        score = scorer.score(
            pd.read_excel(self.root / "dev.xlsx"),
            scorer.read_sheet(self.root / "out" / "answers.xlsx"),
        )
        self.assertEqual(score["confident_answers"]["agree"], 1)
        self.assertEqual(score["h2_bar"]["answered_share"], 0.5)

    def test_a_folder_does_not_mix_settings(self):
        self.confirmed_run(Gateway(answer("4801")))

        code, _, errors = self.confirmed_run(Gateway(answer("4801")), "--reasoning-effort", "low")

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


if __name__ == "__main__":
    unittest.main()
