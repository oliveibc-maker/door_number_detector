import unittest

from PIL import Image

from door_number_detector.core.candidate_selection import CandidateSelector
from door_number_detector.core.controlled import (
    ControlledSearch,
    SearchPlan,
    initial_views,
    zoom_view,
)
from door_number_detector.core.google_street_view import CameraPosition
from door_number_detector.core.guided import SearchLimits
from door_number_detector.core.ocr import OCRReading


class FakeStreetView:
    def __init__(self):
        self.requests = []

    def get_image(self, camera, *, heading, pitch, fov):
        self.requests.append((camera, heading, pitch, fov))
        return Image.new("RGB", (100, 100))

    def get_call_counts(self):
        return len(self.requests), 0


class ControlledOcrSearchTests(unittest.TestCase):
    def test_initial_views_face_target_when_camera_is_far(self):
        camera = CameraPosition(0, 0, 0, False)
        target = CameraPosition(0, 0.001, None, False)
        plan = SearchPlan(tile_offsets=(0, -25, 25), tile_pitches=(0,))

        views = initial_views(camera, target, plan)

        self.assertEqual([view.heading for view in views], [90, 65, 115])
        self.assertTrue(all(view.fov == plan.tile_fov for view in views))

    def test_near_camera_with_road_heading_interleaves_both_sides(self):
        camera = CameraPosition(0, 0, 0, False)
        target = CameraPosition(0, 0, None, False)
        plan = SearchPlan(tile_offsets=(0, 10), tile_pitches=(0,))

        views = initial_views(camera, target, plan)

        self.assertEqual([view.heading for view in views], [90, 270, 100, 280])

    def test_near_camera_without_road_heading_faces_both_directions(self):
        camera = CameraPosition(0, 0, None, False)
        target = CameraPosition(0, 0, None, False)
        plan = SearchPlan(tile_offsets=(0, 10), tile_pitches=(0,))

        views = initial_views(camera, target, plan)

        self.assertEqual([view.heading for view in views], [0, 180, 10, 190])

    def test_ocr_boxes_schedule_zoom_without_model_calls(self):
        street_view = FakeStreetView()
        region = (0.4, 0.4, 0.1, 0.1)

        class ZoomOnlyOcr:
            def extract_observations(self, image):
                if street_view.requests[-1][3] < 30:
                    return [OCRReading("12", 0.99, region, ("12",))]
                return [OCRReading("12?", 0.5, region, ())]

            def extract_crop_observations(self, image):
                return []

        plan = SearchPlan(tile_offsets=(0,), tile_pitches=(0,))
        result = ControlledSearch(
            street_view,
            ZoomOnlyOcr(),
            None,
            CandidateSelector(99),
            limits=SearchLimits(max_images=2),
            plan=plan,
        ).run(
            CameraPosition(0, 0, None, False),
            initial_heading=90,
            target_latitude=0,
            target_longitude=0.001,
        )

        self.assertEqual(result.stop_reason, "candidate_found")
        self.assertEqual((result.image_calls, result.model_calls), (2, 0))
        expected = zoom_view(
            initial_views(
                CameraPosition(0, 0, None, False),
                CameraPosition(0, 0.001, None, False),
                plan,
            )[0],
            Image.new("RGB", (100, 100)),
            region,
        )
        self.assertEqual(
            street_view.requests[1][1:], (expected.heading, expected.pitch, expected.fov)
        )

    def test_ocr_mode_obeys_image_limit(self):
        street_view = FakeStreetView()

        class EmptyOcr:
            def extract_observations(self, image):
                return []

        result = ControlledSearch(
            street_view,
            EmptyOcr(),
            None,
            CandidateSelector(99),
            limits=SearchLimits(max_images=2),
            plan=SearchPlan(tile_offsets=(0, 10, 20), tile_pitches=(0,)),
        ).run(
            CameraPosition(0, 0, None, False),
            initial_heading=90,
            target_latitude=0,
            target_longitude=0.001,
        )

        self.assertEqual(result.stop_reason, "image_budget_exhausted")
        self.assertEqual((result.image_calls, result.model_calls), (2, 0))
        self.assertEqual([request[3] for request in street_view.requests], [30, 30])


if __name__ == "__main__":
    unittest.main()
