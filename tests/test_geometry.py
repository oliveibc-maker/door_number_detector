import math
import unittest

from door_number_detector.core import geometry


class PixelAngleTests(unittest.TestCase):
    def test_centre_column_has_the_view_heading(self):
        self.assertAlmostEqual(geometry.bearing_from_pixel(90, 20, 0.5), 90)

    def test_edge_columns_are_half_the_fov_away(self):
        self.assertAlmostEqual(geometry.bearing_from_pixel(90, 20, 1.0), 100)
        self.assertAlmostEqual(geometry.bearing_from_pixel(90, 20, 0.0), 80)
        self.assertAlmostEqual(geometry.bearing_from_pixel(355, 20, 1.0), 5)

    def test_elevation_is_positive_towards_the_top(self):
        self.assertAlmostEqual(geometry.elevation_from_pixel(0, 20, 0.5), 0)
        self.assertAlmostEqual(geometry.elevation_from_pixel(12, 20, 0.0), 22)

    def test_invalid_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            geometry.bearing_from_pixel(0, 20, 1.5)
        with self.assertRaises(ValueError):
            geometry.elevation_from_pixel(0, 0, 0.5)


class LocalFrameTests(unittest.TestCase):
    def test_metres_north_and_east_round_trip(self):
        frame = geometry.LocalFrame(41.0, -8.0)
        x, y = frame.to_xy(41.0001, -8.0)
        self.assertAlmostEqual(x, 0)
        self.assertAlmostEqual(y, 11.132, places=3)
        latitude, longitude = frame.to_latitude_longitude((10, -5))
        back = frame.to_xy(latitude, longitude)
        self.assertAlmostEqual(back[0], 10, places=6)
        self.assertAlmostEqual(back[1], -5, places=6)


class RayTests(unittest.TestCase):
    def test_ray_meets_the_facade_line(self):
        point = geometry.ray_line_intersection((0, 0), 0, (3, 10), 90)
        self.assertAlmostEqual(point[0], 0)
        self.assertAlmostEqual(point[1], 10)

    def test_line_behind_the_camera_or_nearly_parallel_is_rejected(self):
        self.assertIsNone(geometry.ray_line_intersection((0, 0), 180, (0, 10), 90))
        self.assertIsNone(geometry.ray_line_intersection((0, 0), 80, (0, 10), 90))

    def test_two_rays_triangulate(self):
        point = geometry.intersect_rays([((0, 0), 45), ((10, 0), 315)])
        self.assertAlmostEqual(point[0], 5)
        self.assertAlmostEqual(point[1], 5)

    def test_near_parallel_or_backwards_rays_are_rejected(self):
        self.assertIsNone(geometry.intersect_rays([((0, 0), 45), ((10, 0), 50)]))
        self.assertIsNone(geometry.intersect_rays([((0, 0), 225), ((10, 0), 135)]))
        self.assertIsNone(geometry.intersect_rays([((0, 0), 45)]))

    def test_three_rays_average_their_crossing(self):
        point = geometry.intersect_rays([((0, 0), 45), ((10, 0), 315), ((5, 20), 180)])
        self.assertAlmostEqual(point[0], 5, places=6)
        self.assertAlmostEqual(point[1], 5, places=6)


class AxisTests(unittest.TestCase):
    def test_along_and_across_an_eastward_axis(self):
        self.assertAlmostEqual(geometry.along_axis((5, 3), (0, 0), 90), 5)
        self.assertAlmostEqual(geometry.across_axis((5, 3), (0, 0), 90), -3)
        self.assertAlmostEqual(geometry.across_axis((5, -3), (0, 0), 90), 3)

    def test_distance_and_bearing_helpers(self):
        self.assertAlmostEqual(geometry.distance((0, 0), (3, 4)), 5)
        self.assertAlmostEqual(geometry.bearing_of((1, 0)), 90)
        self.assertAlmostEqual(geometry.bearing_of((0, -1)), 180)
        self.assertAlmostEqual(geometry.angle_difference(350, 10), 20)
        x, y = geometry.unit_vector(90)
        self.assertAlmostEqual(x, 1)
        self.assertAlmostEqual(y, 0, places=12)
        self.assertTrue(math.isclose(geometry.distance((1, 1), (1, 1)), 0))
