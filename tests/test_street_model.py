import math
import unittest

from support.street_synthetic import Door, Settings, Street, street

from door_number_detector.core import street_model
from door_number_detector.core.geometry import LocalFrame, bearing_of
from door_number_detector.core.google_street_view import CameraPosition
from door_number_detector.core.guided import GuidedView
from door_number_detector.core.street_model import (
    Bias,
    DoorObservation,
    DoorTrack,
    Facade,
    NumberedPoint,
    Reading,
    Rule,
    SideModel,
    Slot,
    StreetModel,
    StreetScene,
)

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


# The door-sequence model.


def laid_out(right, left=(), **settings):
    """A street with the given (along, number, readable) doors on each side."""
    doors = [
        Door(side, along, side * 6.0, 1.0, 2.1, "door", number, readable)
        for side, layout in ((1, right), (-1, left))
        for along, number, readable in layout
    ]
    return Street(Settings(**settings), doors=doors)


# Ten is read, twelve is not, fourteen is read, one door has no number, sixteen is read.
RIGHT = [
    (-12.0, "10", True),
    (-6.0, "12", False),
    (0.0, "14", True),
    (6.0, None, False),
    (12.0, "16", True),
]
LEFT = [(-9.0, "1", True), (-3.0, "3", True), (3.0, "5", True), (9.0, "7", True)]


def modelled(layout, index, *, ine=False, records=False, **capture):
    case = layout.case(index, **capture)
    model = street_model.case_street_model(
        case,
        ine_records=layout.ine_points() if ine else (),
        registry_records=layout.records(exclude=index) if records else (),
    )
    return model, model.scene.point(case["target_latitude"], case["target_longitude"])


def at(model, layout, across, along):
    """A true street position in the model's frame."""
    return model.scene.point(*layout.latitude_longitude(across, along))


def synthetic_scene(**cameras):
    """A scene on an eastward road with cameras at the given along positions."""
    positions = {("panorama", name): (0.0, along) for name, along in cameras.items()}
    return StreetScene(LocalFrame(*ORIGIN), (0.0, 0.0), 90.0, "heading", positions, {}, True)


def camera_named(pano_id, along=0.0):
    latitude, longitude = FRAME.to_latitude_longitude((along, 0.0))
    return CameraPosition(latitude, longitude, 90.0, False, pano_id)


def door_seen(camera, left_bearing, span, kind="door"):
    return DoorObservation(camera, left_bearing, span, -20.0, -3.0, kind)


def reading_towards(camera, bearing, elevation, number="12"):
    view = GuidedView(bearing, elevation, 20)
    return Reading(number, 99, camera, view, (0.49, 0.49, 0.02, 0.02))


def slot(along, number=None, *, across=6.0, on_door=True, **fields):
    return Slot(
        1 if across > 0 else -1,
        along,
        across,
        on_door,
        "door" if on_door else "plate",
        True,
        2,
        2,
        number,
        None if number is None else street_model.number_key(number),
        0 if number is None else 2,
        **fields,
    )


def model_of(right=(), left=(), *, facades=(1, -1), ine=(), records=(), bias=None, scales=1.5):
    sides = {
        side: SideModel(
            side,
            Facade(side * 6.0, "doors", 2) if side in facades else None,
            tuple(slots),
            scales,
        )
        for side, slots in ((1, right), (-1, left))
    }
    return StreetModel(
        synthetic_scene(p=0.0), sides, (), tuple(ine), tuple(records), bias, False, {}
    )


class NumberTests(unittest.TestCase):
    def test_keys_are_the_digits_of_a_plain_or_suffixed_number(self):
        self.assertEqual(street_model.number_key("12"), 12)
        self.assertEqual(street_model.number_key(" 12 a "), 12)
        self.assertIsNone(street_model.number_key("LOTE5"))
        self.assertIsNone(street_model.number_key("A12"))

    def test_a_lost_suffix_still_agrees(self):
        self.assertTrue(street_model.compatible_numbers("12", "12a"))
        self.assertTrue(street_model.compatible_numbers("LOTE5", "lote 5"))
        self.assertFalse(street_model.compatible_numbers("12A", "12B"))
        self.assertFalse(street_model.compatible_numbers("12", "14"))

    def test_twelve_and_twelve_a_on_one_door_give_the_suffix_with_a_flag(self):
        self.assertEqual(
            street_model.slot_number(["12", "12", "12A"]), ("12A", frozenset({"mixed_suffix"}))
        )
        self.assertEqual(street_model.slot_number(["12a"]), ("12A", frozenset()))

    def test_the_majority_wins_and_a_tie_gives_no_number(self):
        self.assertEqual(street_model.slot_number(["12", "72", "12"]), ("12", frozenset()))
        self.assertEqual(street_model.slot_number(["12", "14"]), (None, frozenset({"conflicting"})))
        self.assertEqual(
            street_model.slot_number(["12A", "12B"]), (None, frozenset({"conflicting"}))
        )
        self.assertEqual(street_model.slot_number([]), (None, frozenset()))


def wide_frame(heading, *boxes, camera=None):
    frame = {
        "heading": heading,
        "pitch": -5,
        "fov": 40,
        "task": "doors",
        "doors": [
            {"box": box, "kind": "door", "number_visible": "no", "number_text": ""} for box in boxes
        ],
    }
    if camera is not None:
        frame["camera"] = camera
    return frame


def column(offset, fov=40):
    return (math.tan(math.radians(offset)) / math.tan(math.radians(fov / 2)) + 1) / 2


class DoorObservationTests(unittest.TestCase):
    def observations(self, *frames):
        return street_model.door_observations({"camera": C1, "frames": list(frames)})

    def test_a_door_cut_by_the_edge_of_two_wide_tiles_is_one_door(self):
        # The tiles cover 120-160 and 160-200 degrees; the door spans 155-165.
        found = self.observations(
            wide_frame(140, [column(15), 0.3, 1 - column(15), 0.5]),
            wide_frame(180, [0.0, 0.3, column(-15), 0.5]),
        )

        self.assertEqual(len(found), 1)
        self.assertAlmostEqual(found[0].left_bearing, 155, places=5)
        self.assertAlmostEqual(found[0].span, 10, places=5)
        self.assertEqual(found[0].tiles, 2)

    def test_overlapping_views_of_a_door_merge_but_two_boxes_of_a_tile_do_not(self):
        left, right = column(-5), column(5)
        box = [left, 0.3, right - left, 0.5]
        shifted = [column(-15), 0.3, column(-5) - column(-15), 0.5]

        self.assertEqual(len(self.observations(wide_frame(180, box), wide_frame(190, shifted))), 1)
        self.assertEqual(len(self.observations(wide_frame(180, box, box))), 2)

    def test_number_tiles_hold_no_doors_and_door_tiles_no_readings(self):
        case = case_with([frame_for(C1, (0, 0), "12"), wide_frame(0, [0.4, 0.3, 0.1, 0.5])], [C1])

        self.assertTrue(street_model.has_door_inventory(case))
        self.assertEqual(len(street_model.door_observations(case)), 1)
        self.assertEqual(len(street_model.case_readings(case)), 1)

    def test_readings_of_one_plate_in_overlapping_tiles_make_one_observation(self):
        frames = [frame_for(C1, (0, 0), "12", heading_offset=offset) for offset in (-4, 4)]
        frames.append(frame_for(C1, (6, 0), "14"))
        readings = street_model.case_readings(case_with(frames, [C1]))

        found = street_model.plate_observations(readings)

        self.assertEqual(sorted(len(item.readings) for item in found), [1, 2])
        self.assertEqual({item.kind for item in found}, {"plate"})


class SceneTests(unittest.TestCase):
    def test_the_axis_comes_from_the_panoramas_and_a_side_street_is_left_out(self):
        cameras = [camera_at(x, -8, f"p{x}", road_heading=None) for x in (-10, 0, 10, 20)]
        cameras.append(camera_at(2, -30, "side", road_heading=None))
        case = case_with([], cameras)
        case["target_latitude"] += 0.001  # the target plays no part

        scene = street_model.street_scene(case)

        self.assertEqual(scene.axis_source, "cameras")
        self.assertAlmostEqual((scene.axis_bearing - 90 + 90) % 180 - 90, 0, delta=1)
        self.assertEqual(len(scene.cameras), 4)
        self.assertEqual(scene.excluded_cameras, 1)
        across, _ = scene.point(*FRAME.to_latitude_longitude((0, -2)))
        self.assertAlmostEqual(abs(across), 6, delta=0.2)

    def test_one_panorama_without_a_heading_gives_no_axis(self):
        case = case_with([], [camera_at(0, -8, "p1", road_heading=None)])

        scene = street_model.street_scene(case)

        self.assertEqual(scene.axis_source, "none")
        self.assertEqual(scene.cameras, {})


class AlignmentTests(unittest.TestCase):
    def purity(self, **noise):
        pure = tracks = 0
        errors = []
        for seed in range(6):
            layout = street(seed=seed, **noise)
            index = len(layout.doors) // 4
            case = layout.case(index, tag=True)
            model = street_model.case_street_model(case)
            for track in model.tracks:
                if track.triangulated:
                    tracks += 1
                    pure += len({ray.observation.number_text for ray in track.rays}) == 1
            errors += [
                abs(abs(side.facade.across_m) - 6.0) for side in model.sides.values() if side.facade
            ]
        return pure / tracks, sorted(errors)[len(errors) // 2]

    def test_doors_seen_from_many_panoramas_become_one_track_each(self):
        share, facade_error = self.purity()

        self.assertGreater(share, 0.95)
        self.assertLess(facade_error, 0.3)

    def test_order_alignment_survives_camera_noise(self):
        share, facade_error = self.purity(camera_m=1.0, box_degrees=0.5)

        self.assertGreater(share, 0.9)
        self.assertLess(facade_error, 1.0)

    def test_a_given_facade_decides_between_crossings(self):
        scene = synthetic_scene(a=0.0, b=12.0)
        first, second = camera_named("a"), camera_named("b", 12.0)
        # One door at 6 m across and 6 m along, seen from both panoramas.
        observations = [door_seen(first, 130.0, 10.0), door_seen(second, 220.0, 10.0)]

        near = street_model.align_panoramas(observations, scene, facades={1: Facade(6.0, "ine", 1)})
        far = street_model.align_panoramas(observations, scene, facades={1: Facade(20.0, "ine", 1)})

        self.assertEqual([len(track.rays) for track in near], [2])
        self.assertEqual([len(track.rays) for track in far], [1, 1])
        placed = street_model.triangulate_tracks(near)[0]
        self.assertTrue(placed.triangulated)
        self.assertAlmostEqual(placed.position[0], 5.5, delta=0.6)
        self.assertAlmostEqual(placed.position[1], 6.0, delta=0.6)


class FacadeTests(unittest.TestCase):
    def track(self, across, side=1, triangulated=True):
        return DoorTrack(side, [], (across, 0.0), triangulated)

    def point(self, across, number="12"):
        return NumberedPoint((across, 0.0), (number,))

    def test_doors_come_before_ine_and_ine_before_the_records(self):
        ine = [self.point(7.0), self.point(9.0), self.point(-5.0), self.point(0.5)]
        records = [self.point(11.0)]
        doors = [self.track(5.0), self.track(6.0), self.track(-4.0, side=-1)]

        found = street_model.estimate_facade(doors, ine, records, 1)
        self.assertEqual((found.across_m, found.source, found.support), (5.5, "doors", 2))
        found = street_model.estimate_facade(doors, ine, records, -1)
        self.assertEqual((found.across_m, found.source), (-5.0, "ine"))
        # A road-snapped point (0.5 m) says nothing about the facade.
        found = street_model.estimate_facade([self.track(5.0)], ine, records, 1)
        self.assertEqual((found.across_m, found.source), (8.0, "ine"))
        found = street_model.estimate_facade([], [], records, 1)
        self.assertEqual((found.across_m, found.source), (11.0, "registry"))
        self.assertIsNone(street_model.estimate_facade([], [], records, -1))
        self.assertIsNone(
            street_model.estimate_facade([self.track(5.0, triangulated=False)] * 3, [], [], 1)
        )


class AttachTests(unittest.TestCase):
    def setUp(self):
        self.scene = synthetic_scene(a=0.0)
        self.camera = camera_named("a")
        self.tracks = street_model.align_panoramas(
            [door_seen(self.camera, 170.0, 5.0), door_seen(self.camera, 176.0, 5.0)], self.scene
        )

    def attach(self, bearing, elevation, camera=None):
        for track in self.tracks:
            track.readings.clear()
        left = street_model.attach_numbers(
            [reading_towards(camera or self.camera, bearing, elevation)], self.tracks, self.scene
        )
        taken = [track.rays[0].observation.left_bearing for track in self.tracks if track.readings]
        return taken, len(left)

    def test_a_reading_goes_to_the_door_it_sits_on(self):
        self.assertEqual(self.attach(178.5, -5.0), ([176.0], 0))
        self.assertEqual(self.attach(171.0, -12.0), ([170.0], 0))
        self.assertEqual(self.attach(175.3, -5.0), ([170.0], 0))

    def test_it_may_sit_a_fifth_of_the_door_height_above_it(self):
        # The door spans -20 to -3 degrees, so up to 0.4 counts.
        self.assertEqual(self.attach(178.5, 0.2), ([176.0], 0))
        self.assertEqual(self.attach(178.5, 1.0), ([], 1))
        self.assertEqual(self.attach(178.5, -22.0), ([], 1))

    def test_beyond_a_degree_or_from_another_panorama_it_is_not_that_door(self):
        self.assertEqual(self.attach(181.8, -5.0), ([176.0], 0))
        self.assertEqual(self.attach(182.5, -5.0), ([], 1))
        # A panorama that is not on this road is left out altogether.
        self.assertEqual(self.attach(178.5, -5.0, camera_named("elsewhere")), ([], 0))


class WallPlateTests(unittest.TestCase):
    """A door at 6 m across and 0 m along, seen by panorama a; b is 15 m further on."""

    def build(self, *readings):
        scene = synthetic_scene(a=0.0, b=15.0)
        return street_model.build_street_model(
            scene,
            [door_seen(camera_named("a"), 175.0, 10.0)],
            readings,
            ine_points=[NumberedPoint((6.0, 0.0), ("12",))],
        )

    def towards_the_door(self, number="12"):
        bearing = (90 + bearing_of((6.0, -15.0))) % 360
        return reading_towards(camera_named("b", 15.0), bearing, -4.0, number)

    def test_a_plate_read_where_the_door_was_not_seen_joins_the_door(self):
        model = self.build(self.towards_the_door())

        (only,) = model.sides[1].slots
        self.assertEqual((only.number, only.on_door), ("12", True))
        self.assertEqual(model.counts["readings_joined_to_doors"], 1)
        self.assertEqual(model.counts["wall_slots"], 0)

    def test_a_plate_beside_a_door_its_own_panorama_saw_stays_on_the_wall(self):
        model = self.build(reading_towards(camera_named("a"), 188.0, -4.0))

        self.assertEqual(
            sorted((item.on_door, item.number or "") for item in model.sides[1].slots),
            [(False, "12"), (True, "")],
        )
        self.assertEqual(model.counts["readings_on_walls"], 1)

    def test_plates_with_other_numbers_stay_apart(self):
        model = self.build(self.towards_the_door(), self.towards_the_door("48"))

        self.assertEqual(sorted(item.number for item in model.sides[1].slots), ["12", "48"])


class SequenceTests(unittest.TestCase):
    def test_a_number_out_of_line_is_flagged_and_kept(self):
        slots = [slot(along, str(number)) for along, number in zip((0, 5, 10, 15), (2, 4, 6, 8))]
        slots.append(slot(20.0, "40"))
        ine = [NumberedPoint((6.0, 60.0), ("10",)), NumberedPoint((-6.0, 90.0), ("12",))]

        fitted = street_model.fit_sequence(SideModel(1, None, tuple(slots)), ine)

        self.assertEqual(
            [item.number for item in fitted.slots if "out_of_sequence" in item.flags], ["40"]
        )
        self.assertEqual(len(fitted.slots), 5)
        self.assertEqual(fitted.points_out_of_sequence, 1)
        self.assertEqual(fitted.residual_scale_m, 1.5)
        self.assertFalse(fitted.mixed_parity)

    def test_uneven_doors_widen_the_residual_scale(self):
        alongs = (0, 9, 10, 19, 20, 29)
        slots = [slot(along, str(2 * index + 2)) for index, along in enumerate(alongs)]

        fitted = street_model.fit_sequence(SideModel(1, None, tuple(slots)))

        self.assertGreater(fitted.residual_scale_m, 2.0)

    def test_odd_and_even_are_fitted_apart(self):
        slots = [slot(along, str(number)) for along, number in zip(range(0, 30, 5), range(1, 7))]

        fitted = street_model.fit_sequence(SideModel(1, None, tuple(slots)))

        self.assertTrue(fitted.mixed_parity)
        self.assertFalse(any(item.flags for item in fitted.slots))


class BiasTests(unittest.TestCase):
    def records(self, count):
        return [
            NumberedPoint((7.0, 10.0 * index + 3.0), (str(2 * index + 2),))
            for index in range(count)
        ]

    def sides(self):
        slots = tuple(slot(10.0 * index, str(2 * index + 2)) for index in range(3))
        return [SideModel(1, None, slots + (slot(200.0, "2"),))]

    def test_three_matches_give_the_median_offset(self):
        found = street_model.estimate_bias(self.records(3), self.sides())

        self.assertEqual(found, Bias(1.0, 3.0, 3))

    def test_two_matches_or_unknown_numbers_give_nothing(self):
        self.assertIsNone(street_model.estimate_bias(self.records(2), self.sides()))
        unknown = [NumberedPoint((7.0, 3.0), ("99",))] * 5
        self.assertIsNone(street_model.estimate_bias(unknown, self.sides()))


class AssignTests(unittest.TestCase):
    ROW = (slot(0.0, "10"), slot(6.0, "12"), slot(12.0, "14"))

    def test_the_slot_holding_the_target_answers_directly(self):
        found = street_model.assign((5.0, 6.2), model_of(self.ROW))

        self.assertEqual((found.kind, found.number, found.side), ("direct", "12", 1))
        self.assertAlmostEqual(found.margin_m, 2.8)
        self.assertEqual(found.scale_m, 1.5)
        self.assertIsNone(found.ine_agrees)

    def test_the_margin_must_cover_k_residual_scales(self):
        model = model_of(self.ROW)

        self.assertEqual(street_model.assign((5.0, 4.0), model).reason, "ambiguous_slot")
        self.assertEqual(street_model.assign((5.0, 4.0), model, k=0.5).number, "12")
        self.assertEqual(street_model.assign((5.0, 6.0), model, k=2.5).reason, "ambiguous_slot")
        with self.assertRaises(ValueError):
            street_model.assign((5.0, 6.0), model, k=-1)

    def test_a_slot_owns_at_most_six_metres_each_way(self):
        self.assertEqual(
            street_model.slot_intervals([slot(0.0), slot(4.0), slot(30.0)]),
            [(-6.0, 2.0), (2.0, 10.0), (24.0, 36.0)],
        )
        model = model_of(self.ROW)
        self.assertEqual(street_model.assign((5.0, 18.5), model).reason, "target_outside_span")
        self.assertEqual(street_model.assign((5.0, -7.0), model).reason, "target_outside_span")

    def test_an_unread_door_between_two_numbers_is_inferred(self):
        row = (slot(0.0, "10"), slot(6.0), slot(12.0, "14"))

        found = street_model.assign((5.0, 6.0), model_of(row))

        self.assertEqual((found.kind, found.number), ("inferred", "12"))
        agreeing = model_of(row, ine=[NumberedPoint((6.0, 7.0), ("12",))])
        self.assertTrue(street_model.assign((5.0, 6.0), agreeing).ine_agrees)
        other = model_of(row, ine=[NumberedPoint((6.0, 7.0), ("40",))])
        self.assertEqual(street_model.assign((5.0, 6.0), other).reason, "unread_slot")

    def test_inference_needs_exactly_one_missing_number(self):
        for before, after in (("10", "12"), ("10", "16")):
            row = (slot(0.0, before), slot(6.0), slot(12.0, after))
            with self.subTest(before=before, after=after):
                self.assertEqual(street_model.assign((5.0, 6.0), model_of(row)).number, None)
        flagged = (
            slot(0.0, "10", flags=frozenset({"out_of_sequence"})),
            slot(6.0),
            slot(12.0, "14"),
        )
        self.assertEqual(street_model.assign((5.0, 6.0), model_of(flagged)).reason, "unread_slot")

    def test_a_covered_door_without_readings_has_no_visible_number(self):
        row = (slot(0.0, "10"), slot(6.0, covered_cameras=2), slot(12.0, "12"))

        found = street_model.assign((5.0, 6.0), model_of(row))

        self.assertEqual((found.kind, found.number), ("no_number_seen", None))
        for door in (slot(6.0, covered_cameras=1), slot(6.0, covered_cameras=3, number_seen=True)):
            with self.subTest(door=door):
                unsure = model_of((row[0], door, row[2]))
                self.assertEqual(street_model.assign((5.0, 6.0), unsure).reason, "unread_slot")
        alone = model_of((slot(6.0, covered_cameras=2),))
        self.assertEqual(street_model.assign((5.0, 6.0), alone).reason, "unread_slot")

    def test_conflicting_readings_are_never_answered(self):
        row = (slot(0.0, "10"), slot(6.0, flags=frozenset({"conflicting"})), slot(12.0, "14"))

        self.assertEqual(street_model.assign((5.0, 6.0), model_of(row)).reason, "ambiguous_slot")

    def test_a_road_snapped_target_needs_one_side_with_doors_near_it(self):
        both = model_of(self.ROW, [slot(6.0, "11", across=-6.0)])
        self.assertEqual(street_model.assign((1.0, 6.0), both).reason, "side_ambiguous")
        self.assertEqual(street_model.assign((-5.0, 6.0), both).number, "11")
        far = model_of(self.ROW, [slot(60.0, "11", across=-6.0)])
        self.assertEqual(street_model.assign((1.0, 6.0), far).number, "12")
        self.assertEqual(street_model.assign((1.0, 100.0), far).reason, "side_ambiguous")

    def test_missing_facade_doors_or_imagery_abstain(self):
        self.assertEqual(street_model.assign((5.0, 6.0), model_of(facades=())).reason, "no_facade")
        self.assertEqual(
            street_model.assign((-5.0, 6.0), model_of(self.ROW, facades=(1,))).reason, "no_facade"
        )
        self.assertEqual(street_model.assign((5.0, 6.0), model_of()).reason, "no_doors")
        self.assertEqual(street_model.assign((-5.0, 6.0), model_of(self.ROW)).reason, "no_doors")
        empty = street_model.case_street_model(case_with([], [C1, C2]))
        self.assertEqual(street_model.assign((5.0, 6.0), empty).reason, "no_imagery")

    def test_the_bias_is_taken_off_the_target_first(self):
        model = model_of(self.ROW, bias=Bias(4.0, 6.0, 3))

        self.assertEqual(street_model.assign((9.0, 6.0), model).number, "10")

    def test_the_numbered_records_are_reported_as_agreeing_or_not(self):
        model = model_of(self.ROW, records=[NumberedPoint((6.0, 6.0), ("48",))])

        self.assertFalse(street_model.assign((5.0, 6.0), model).registry_agrees)


class SyntheticStreetTests(unittest.TestCase):
    def test_each_kind_of_door_gets_its_kind_of_answer(self):
        layout = laid_out(RIGHT, LEFT)
        expected = {
            0: ("direct", "10"),
            1: ("inferred", "12"),
            2: ("direct", "14"),
            3: ("no_number_seen", None),
            4: ("direct", "16"),
            6: ("direct", "3"),
            7: ("direct", "5"),
        }
        for index, answer in expected.items():
            with self.subTest(door=index):
                model, target = modelled(layout, index)
                found = street_model.assign(target, model)
                self.assertEqual((found.kind, found.number), answer, found.reason)

    def test_the_direction_of_the_road_does_not_matter(self):
        layout = laid_out(RIGHT, LEFT, road_bearing=250.0)
        model, target = modelled(layout, 2)

        self.assertEqual(street_model.assign(target, model).number, "14")

    def test_a_target_between_doors_or_on_an_unread_street_abstains(self):
        layout = laid_out(RIGHT, LEFT)
        model, _ = modelled(layout, 2)
        between = street_model.assign(at(model, layout, 6.0, 3.0), model)
        self.assertEqual(between.reason, "ambiguous_slot")
        self.assertEqual(
            street_model.assign(at(model, layout, 0.0, 0.0), model).reason, "side_ambiguous"
        )
        unread = laid_out([(along, number, False) for along, number, _ in RIGHT])
        model, target = modelled(unread, 2)
        self.assertEqual(street_model.assign(target, model).reason, "unread_slot")

    def test_the_database_bias_is_found_and_removed(self):
        layout = laid_out(RIGHT, LEFT, database_bias_m=(1.0, 3.0), record_noise_m=0.0)
        model, target = modelled(layout, 2, records=True)

        self.assertAlmostEqual(model.bias.along_m, 3.0, delta=0.4)
        self.assertAlmostEqual(model.bias.across_m, 1.0, delta=0.4)
        self.assertEqual(street_model.assign(target, model).number, "14")
        unaided, target = modelled(layout, 2)
        self.assertNotEqual(street_model.assign(target, unaided).number, "14")

    def test_without_a_door_inventory_every_reading_is_a_wall_plate(self):
        layout = laid_out(RIGHT, LEFT)
        model, target = modelled(layout, 2, doors=False)

        self.assertTrue(model.plate_mode)
        self.assertTrue(
            all(not item.on_door for side in model.sides.values() for item in side.slots)
        )
        self.assertEqual(model.sides[1].facade.source, "doors")
        found = street_model.assign(target, model)
        self.assertEqual((found.kind, found.number), ("direct", "14"))

    def test_readable_doors_are_not_given_a_neighbours_number(self):
        answered = wrong = 0
        for seed in range(6):
            layout = street(seed=seed, box_degrees=0.5)
            for index in [i for i, door in enumerate(layout.doors) if abs(door.along) < 20][:5]:
                model, target = modelled(layout, index, ine=True, records=True)
                found = street_model.assign(target, model)
                if found.kind == "direct":
                    answered += 1
                    wrong += found.number != layout.doors[index].number
        self.assertGreater(answered, 8)
        self.assertLessEqual(wrong, 1)
