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


class PrincipalBearingTests(unittest.TestCase):
    def test_direction_of_points_on_a_line(self):
        for bearing in (0, 45, 90, 135, 170):
            with self.subTest(bearing=bearing):
                dx, dy = geometry.unit_vector(bearing)
                points = [(t * dx, t * dy) for t in (-12, 0, 9, 21)]
                found = geometry.principal_bearing(points)
                # A line has no direction sign, so compare modulo 180.
                self.assertAlmostEqual((found - bearing + 90) % 180 - 90, 0, places=6)

    def test_scatter_across_the_line_barely_turns_it(self):
        points = [(0, 1), (10, -1), (20, 1), (30, -1), (40, 0)]
        self.assertAlmostEqual(geometry.principal_bearing(points), 90, delta=3)

    def test_a_tight_cluster_has_no_direction(self):
        self.assertIsNone(geometry.principal_bearing([]))
        self.assertIsNone(geometry.principal_bearing([(1, 1)]))
        self.assertIsNone(geometry.principal_bearing([(0, 0), (1, 2), (2, 0)]))


class ImpliedWidthTests(unittest.TestCase):
    def test_width_grows_with_angle_and_distance(self):
        angle = 2 * math.degrees(math.atan(0.5 / 10))
        self.assertAlmostEqual(geometry.implied_width_m(angle, 10), 1.0)
        self.assertAlmostEqual(geometry.implied_width_m(angle, 20), 2.0)
        self.assertAlmostEqual(geometry.implied_width_m(90, 1), 2.0)
        self.assertEqual(geometry.implied_width_m(0, 10), 0)

    def test_invalid_inputs_are_rejected(self):
        for angle, distance in ((-1, 5), (180, 5), (math.nan, 5), (10, -1), (10, math.inf)):
            with self.subTest(angle=angle, distance=distance), self.assertRaises(ValueError):
                geometry.implied_width_m(angle, distance)


class RobustMedianTests(unittest.TestCase):
    def test_odd_and_even_counts(self):
        self.assertEqual(geometry.robust_median([3, 1, 2]), 2)
        self.assertEqual(geometry.robust_median([4, 1, 3, 2]), 2.5)
        self.assertEqual(geometry.robust_median([7]), 7)

    def test_nothing_usable_gives_none(self):
        self.assertIsNone(geometry.robust_median([]))
        self.assertIsNone(geometry.robust_median([math.nan, math.inf]))
        self.assertIsNone(geometry.robust_median([1, 2], [0, 0]))

    def test_non_finite_values_are_ignored(self):
        self.assertEqual(geometry.robust_median([1, math.nan, 3, -math.inf]), 2)

    def test_weights_move_the_median(self):
        self.assertEqual(geometry.robust_median([1, 2, 10], [0.3, 0.3, 1.0]), 10)
        self.assertEqual(geometry.robust_median([1, 2, 10], [1.0, 0.3, 0.3]), 1)
        self.assertEqual(geometry.robust_median([1, 2, 3, 4], [0.3] * 4), 2.5)
        self.assertEqual(geometry.robust_median([1, 5, 9], [1, 0, 1]), 5)

    def test_invalid_weights_are_rejected(self):
        for weights in ([1], [1, -1], [1, math.nan]):
            with self.subTest(weights=weights), self.assertRaises(ValueError):
                geometry.robust_median([1, 2], weights)


class TheilSenTests(unittest.TestCase):
    def test_exact_line_is_recovered(self):
        slope, offset = geometry.theil_sen([(x, 3 * x - 4) for x in (0, 1, 5, 9)])
        self.assertAlmostEqual(slope, 3)
        self.assertAlmostEqual(offset, -4)

    def test_a_wild_point_does_not_move_the_line(self):
        points = [(x, -2 * x + 1) for x in range(7)] + [(7, 500)]
        slope, offset = geometry.theil_sen(points)
        self.assertAlmostEqual(slope, -2)
        self.assertAlmostEqual(offset, 1)

    def test_light_points_are_outvoted_by_heavy_ones(self):
        heavy = [(x, x) for x in (0, 1, 2)]
        light = [(x, x + 20) for x in (3, 4, 5, 6)]
        slope, offset = geometry.theil_sen(heavy + light, [1.0] * 3 + [0.1] * 4)
        self.assertAlmostEqual(slope, 1)
        self.assertAlmostEqual(offset, 0)

    def test_repeated_x_values_are_skipped_pairwise(self):
        slope, offset = geometry.theil_sen([(0, 0), (0, 2), (10, 11)])
        self.assertAlmostEqual(slope, 1)
        self.assertAlmostEqual(offset, 1)

    def test_no_two_different_x_values_gives_none(self):
        self.assertIsNone(geometry.theil_sen([]))
        self.assertIsNone(geometry.theil_sen([(1, 2)]))
        self.assertIsNone(geometry.theil_sen([(1, 2), (1, 5)]))
        with self.assertRaises(ValueError):
            geometry.theil_sen([(1, 2), (3, 4)], [1])


def gap_cost(left, right):
    return abs(left - right)


class AlignOrderedTests(unittest.TestCase):
    """Doors along a street as along-axis positions; the cost is how far two are apart."""

    def test_equal_sequences_match_one_to_one(self):
        self.assertEqual(
            geometry.align_ordered([0, 5, 11], [0.2, 5.1, 10.8], gap_cost, 2),
            [(0, 0), (1, 1), (2, 2)],
        )

    def test_door_missing_on_the_left(self):
        self.assertEqual(
            geometry.align_ordered([0, 11, 16], [0, 5, 11, 16], gap_cost, 2),
            [(0, 0), (1, 2), (2, 3)],
        )

    def test_door_missing_on_the_right(self):
        self.assertEqual(
            geometry.align_ordered([0, 5, 11, 16], [0, 5, 16], gap_cost, 2),
            [(0, 0), (1, 1), (3, 2)],
        )

    def test_doors_missing_on_both_sides_and_at_the_ends(self):
        self.assertEqual(
            geometry.align_ordered([0, 5, 11, 22], [5.2, 11.1, 16, 22.3, 29], gap_cost, 2),
            [(1, 0), (2, 1), (3, 3)],
        )

    def test_matches_never_cross(self):
        pairs = geometry.align_ordered([0, 10], [10, 0], gap_cost, 2)
        self.assertEqual(len(pairs), 1)
        self.assertIn(pairs[0], [(0, 1), (1, 0)])

    def test_order_beats_the_closest_single_pair(self):
        # Both pairs are 3 apart in order; matching the closest pair alone would cost more.
        self.assertEqual(geometry.align_ordered([3, 6], [6, 9], gap_cost, 4), [(0, 0), (1, 1)])

    def test_incompatible_pairs_are_never_matched(self):
        def kinds(left, right):
            return 0 if left == right else math.inf

        self.assertEqual(
            geometry.align_ordered(["door", "garage", "door"], ["door", "door"], kinds, 2),
            [(0, 0), (2, 1)],
        )
        self.assertEqual(geometry.align_ordered(["gate"], ["door"], kinds, 100), [])

    def test_a_pair_costing_more_than_two_skips_is_left_apart(self):
        self.assertEqual(geometry.align_ordered([0], [4], gap_cost, 2), [(0, 0)])
        self.assertEqual(geometry.align_ordered([0], [4.1], gap_cost, 2), [])

    def test_empty_sequences_have_no_matches(self):
        self.assertEqual(geometry.align_ordered([], [1], gap_cost, 2), [])
        self.assertEqual(geometry.align_ordered([1], [], gap_cost, 2), [])
        self.assertEqual(geometry.align_ordered([], [], gap_cost, 2), [])

    def test_invalid_costs_are_rejected(self):
        for skip_cost in (-1, math.inf, math.nan):
            with self.subTest(skip_cost=skip_cost), self.assertRaises(ValueError):
                geometry.align_ordered([1], [1], gap_cost, skip_cost)
        for pair_cost in (-1, math.nan):
            with self.subTest(pair_cost=pair_cost), self.assertRaises(ValueError):
                geometry.align_ordered([1], [1], lambda left, right: pair_cost, 2)
