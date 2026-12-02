import unittest

from door_number_detector.core import panoramas
from door_number_detector.core.google_street_view import (
    CameraPosition,
    NoImageryAvailable,
    StreetViewFetcher,
)

ORIGIN = (41.0, -8.0)


def offset(east_m, north_m):
    latitude, longitude = StreetViewFetcher._offset_coordinate(*ORIGIN, 0, north_m)
    return StreetViewFetcher._offset_coordinate(latitude, longitude, 90, east_m)


class FakeStreetView:
    """Returns the panorama nearest to the requested point, like the metadata API."""

    def __init__(self, cameras, *, radius_m=50):
        self.cameras = cameras
        self.radius_m = radius_m
        self.metadata_calls = 0

    def resolve_camera(self, latitude, longitude):
        self.metadata_calls += 1
        probe = CameraPosition(latitude, longitude, None, False)
        nearest = min(self.cameras, key=lambda camera: StreetViewFetcher.distance_m(camera, probe))
        if StreetViewFetcher.distance_m(nearest, probe) > self.radius_m:
            raise NoImageryAvailable("none")
        return nearest

    def get_call_counts(self):
        return 0, self.metadata_calls


def road_cameras(*east_positions, road_heading=90):
    return [
        CameraPosition(*offset(east, 0), road_heading, False, f"p{index}", "2024-05")
        for index, east in enumerate(east_positions)
    ]


class RoadAxisTests(unittest.TestCase):
    def test_a_reported_heading_wins(self):
        self.assertEqual(
            panoramas.road_axis(road_cameras(0, 10, road_heading=270)), (270, "heading")
        )

    def test_without_headings_the_line_through_the_panoramas_is_the_road(self):
        bearing, source = panoramas.road_axis(road_cameras(-20, -10, 0, 10, road_heading=None))

        self.assertEqual(source, "cameras")
        self.assertAlmostEqual(bearing, 90, places=1)

    def test_one_panorama_without_a_heading_gives_nothing(self):
        self.assertIsNone(panoramas.road_axis(road_cameras(0, road_heading=None)))
        self.assertIsNone(panoramas.road_axis([]))


class DiscoverPanoramasTests(unittest.TestCase):
    def test_finds_the_nearest_panoramas_along_the_road(self):
        street_view = FakeStreetView(road_cameras(-30, -20, -10, 0, 10, 20, 30, 60))
        target = offset(0, 3)

        found = panoramas.discover_panoramas(street_view, *target)

        self.assertEqual([item.camera.pano_id for item in found], ["p3", "p2", "p4", "p1", "p5"])
        self.assertAlmostEqual(found[0].distance_m, 3, places=1)
        self.assertAlmostEqual(found[1].distance_m, 10.44, places=1)
        self.assertLessEqual(street_view.metadata_calls, 9)
        self.assertEqual(found[0].camera.date, "2024-05")

    def test_distance_and_count_limits_apply(self):
        street_view = FakeStreetView(road_cameras(-30, -20, -10, 0, 10, 20, 30))

        found = panoramas.discover_panoramas(
            street_view, *offset(0, 3), max_panoramas=2, max_distance_m=15
        )

        self.assertEqual([item.camera.pano_id for item in found], ["p3", "p2"])

    def test_no_coverage_gives_an_empty_list(self):
        street_view = FakeStreetView(road_cameras(0), radius_m=5)
        self.assertEqual(panoramas.discover_panoramas(street_view, *offset(0, 200)), [])

    def test_probes_cross_the_camera_target_line_without_a_road_heading(self):
        street_view = FakeStreetView(road_cameras(-10, 0, 10, road_heading=None))

        found = panoramas.discover_panoramas(street_view, *offset(0, 4))

        self.assertEqual({item.camera.pano_id for item in found}, {"p0", "p1", "p2"})

    def test_fallback_cameras_are_ignored(self):
        class FallbackStreetView:
            def resolve_camera(self, latitude, longitude):
                return CameraPosition(latitude, longitude, None, True)

        self.assertEqual(panoramas.discover_panoramas(FallbackStreetView(), *ORIGIN), [])

    def test_invalid_limits_are_rejected(self):
        with self.assertRaises(ValueError):
            panoramas.discover_panoramas(FakeStreetView([]), *ORIGIN, max_panoramas=0)
        with self.assertRaises(ValueError):
            panoramas.discover_panoramas(FakeStreetView([]), *ORIGIN, max_distance_m=0)
