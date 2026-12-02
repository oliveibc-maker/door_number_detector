import math
import unittest

from door_number_detector.core import street_model
from door_number_detector.core.geometry import LocalFrame, bearing_of
from door_number_detector.core.street_model import Rule

# A synthetic street: the facade runs east-west through the target, cameras stand on
# the road 8 m to the south. Nothing here is a real location.
ORIGIN = (41.0, -8.0)
FRAME = LocalFrame(*ORIGIN)


def camera_at(x, y, pano_id, *, road_heading=90):
    latitude, longitude = FRAME.to_latitude_longitude((x, y))
    return {
        "latitude": latitude,
        "longitude": longitude,
        "pano_id": pano_id,
        "road_heading": road_heading,
    }


def frame_for(camera, plate_xy, number, *, heading_offset=0.0, fov=20, confidence=0.99):
    """A frame whose view is `heading_offset` degrees left of the plate, with the plate's
    box placed where the geometry says it appears."""
    camera_xy = FRAME.to_xy(camera["latitude"], camera["longitude"])
    bearing = bearing_of((plate_xy[0] - camera_xy[0], plate_xy[1] - camera_xy[1]))
    heading = (bearing - heading_offset) % 360
    cx = (math.tan(math.radians(heading_offset)) / math.tan(math.radians(fov / 2)) + 1) / 2
    return {
        "camera": camera,
        "heading": heading,
        "pitch": 0,
        "fov": fov,
        "ocr": [{"text": number, "confidence": confidence, "box": [cx - 0.02, 0.45, 0.04, 0.05]}],
    }


def case_with(frames, cameras, *, label="12"):
    return {
        "id": "c0001",
        "category": "visible",
        "label": label,
        "heading": 0,
        "target_latitude": ORIGIN[0],
        "target_longitude": ORIGIN[1],
        "camera": cameras[0],
        "neighbors": cameras[1:],
        "frames": frames,
    }


C1 = camera_at(-5, -8, "p1")
C2 = camera_at(7, -8, "p2")
PLATES = {"10": (-7, 0), "12": (0, 0), "14": (7, 0)}


def plates_by_number(plates):
    return {plate.number: plate for plate in plates}


class LocaliseTests(unittest.TestCase):
    def test_two_cameras_triangulate_each_plate(self):
        frames = [
            frame_for(camera, xy, number, heading_offset=offset)
            for camera, offset in ((C1, -4), (C2, 6))
            for number, xy in PLATES.items()
        ]
        case = case_with(frames, [C1, C2])

        scene = street_model.case_scene(case)
        plates, counts = street_model.localise(street_model.case_readings(case), scene)

        self.assertEqual(scene.axis_bearing, 90)
        self.assertEqual(counts, {"rays": 6, "unlocalised_rays": 0, "conflicts_dropped": 0})
        by_number = plates_by_number(plates)
        self.assertEqual(set(by_number), set(PLATES))
        for number, (x, y) in PLATES.items():
            plate = by_number[number]
            self.assertTrue(plate.triangulated)
            self.assertEqual((plate.cameras, plate.tiles), (2, 2))
            self.assertAlmostEqual(plate.position[0], x, delta=0.3)
            self.assertAlmostEqual(plate.position[1], y, delta=0.3)
            self.assertAlmostEqual(plate.along_m, x, delta=0.3)
            self.assertAlmostEqual(plate.across_m, 0, delta=0.3)
        self.assertEqual(plates[0].number, "12")

    def test_one_camera_places_plates_on_the_facade_line(self):
        frames = [frame_for(C1, xy, number) for number, xy in PLATES.items()]
        case = case_with(frames, [C1])

        plates, counts = street_model.localise(
            street_model.case_readings(case), street_model.case_scene(case)
        )

        self.assertEqual(counts["unlocalised_rays"], 0)
        by_number = plates_by_number(plates)
        for number, (x, y) in PLATES.items():
            self.assertFalse(by_number[number].triangulated)
            self.assertAlmostEqual(by_number[number].position[0], x, delta=0.2)
            self.assertAlmostEqual(by_number[number].position[1], y, delta=0.2)
            self.assertEqual(by_number[number].cameras, 1)

    def test_rays_towards_the_other_side_of_the_road_are_not_placed(self):
        case = case_with([frame_for(C1, (0, -16), "99")], [C1])

        plates, counts = street_model.localise(
            street_model.case_readings(case), street_model.case_scene(case)
        )

        self.assertEqual(plates, [])
        self.assertEqual(counts["unlocalised_rays"], 1)

    def test_a_weak_misreading_on_top_of_a_plate_is_dropped(self):
        frames = [frame_for(C1, PLATES["12"], "12", heading_offset=offset) for offset in (-5, 0, 5)]
        frames.append(frame_for(C1, PLATES["12"], "72"))
        case = case_with(frames, [C1])

        plates, counts = street_model.localise(
            street_model.case_readings(case), street_model.case_scene(case)
        )

        self.assertEqual([plate.number for plate in plates], ["12"])
        self.assertEqual(plates[0].tiles, 3)
        self.assertEqual(counts["conflicts_dropped"], 1)

    def test_readings_without_a_road_heading_use_the_camera_target_line(self):
        camera = camera_at(0, -8, "p1", road_heading=None)
        case = case_with([frame_for(camera, PLATES["14"], "14")], [camera])

        scene = street_model.case_scene(case)
        plates, _ = street_model.localise(street_model.case_readings(case), scene)

        self.assertAlmostEqual(scene.axis_bearing, 90, places=3)
        self.assertAlmostEqual(plates[0].along_m, 7, delta=0.2)


class DecideTests(unittest.TestCase):
    def plates(self, frames, cameras):
        case = case_with(frames, cameras)
        return street_model.localise(
            street_model.case_readings(case), street_model.case_scene(case)
        )[0]

    def test_nearest_plate_is_the_direct_answer(self):
        plates = self.plates([frame_for(C1, xy, n) for n, xy in PLATES.items()], [C1])

        decision = street_model.decide(plates, Rule())

        self.assertEqual((decision.number, decision.kind), ("12", "direct"))
        self.assertEqual(decision.plate.number, "12")

    def test_missing_plate_is_inferred_only_when_allowed(self):
        plates = self.plates([frame_for(C1, PLATES[n], n) for n in ("10", "14")], [C1])

        self.assertEqual(street_model.decide(plates, Rule()).reason, "none_near")
        decision = street_model.decide(plates, Rule(infer=True))
        self.assertEqual(
            (decision.number, decision.kind, decision.reason), ("12", "inferred", "between")
        )

    def test_rival_plate_within_the_margin_abstains(self):
        frames = [frame_for(C1, (0, 0), "12"), frame_for(C1, (1.0, 0), "14")]
        plates = self.plates(frames, [C1])

        self.assertEqual(street_model.decide(plates, Rule(margin_m=2)).reason, "ambiguous")
        self.assertEqual(street_model.decide(plates, Rule(margin_m=0)).number, "12")

    def test_support_requirements_abstain_as_weak(self):
        plates = self.plates([frame_for(C1, PLATES["12"], "12")], [C1])

        decision = street_model.decide(plates, Rule(min_cameras=2))

        self.assertEqual((decision.number, decision.reason), (None, "weak"))
        self.assertEqual(street_model.decide(plates, Rule(min_tiles=2)).reason, "weak")

    def test_no_plates_abstains(self):
        self.assertEqual(street_model.decide([], Rule()).reason, "no_plates")

    def test_rule_validation(self):
        with self.assertRaises(ValueError):
            Rule(max_distance_m=0)
        with self.assertRaises(ValueError):
            Rule(min_cameras=0)


class InferBetweenTests(unittest.TestCase):
    def plate(self, number, along, across=0.0):
        return street_model.Plate(
            number, (along, across), abs(along), along, across, 1, 1, 99, False
        )

    def test_odd_even_scheme_infers_the_middle_number(self):
        plates = [self.plate("10", -6), self.plate("14", 6)]
        self.assertEqual(street_model.infer_between(plates), "12")
        self.assertEqual(
            street_model.infer_between([self.plate("11", -6), self.plate("15", 6)]), "13"
        )

    def test_consecutive_scheme_is_recognised_from_mixed_parity(self):
        plates = [self.plate("7", -14), self.plate("10", -6), self.plate("12", 6)]
        self.assertEqual(street_model.infer_between(plates), "11")

    def test_adjacent_numbers_or_wide_gaps_are_not_bridged(self):
        self.assertIsNone(street_model.infer_between([self.plate("10", -6), self.plate("12", 6)]))
        self.assertIsNone(street_model.infer_between([self.plate("10", -6), self.plate("16", 6)]))
        self.assertIsNone(street_model.infer_between([self.plate("10", -20), self.plate("14", 20)]))
        self.assertIsNone(street_model.infer_between([self.plate("10", 2), self.plate("14", 8)]))

    def test_plates_across_the_road_and_suffixed_numbers_are_ignored(self):
        plates = [self.plate("10", -6), self.plate("14", 6, across=9), self.plate("12A", 5)]
        self.assertIsNone(street_model.infer_between(plates))
