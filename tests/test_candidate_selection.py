import unittest

from door_number_detector.core.candidate_selection import (
    AgreementSelector,
    Candidate,
    CandidateSelector,
    Decision,
)


def candidate(number, confidence, heading_offset=0):
    return Candidate(
        number=number,
        confidence=confidence,
        heading_offset=heading_offset,
        pitch=0,
        fov=10,
    )


def accepted(winner):
    return Decision(winner, accepted=True)


class CandidateSelectorTests(unittest.TestCase):
    def setUp(self):
        self.selector = CandidateSelector(confidence_threshold=70)

    def test_clean_candidate_replaces_year_watermark(self):
        decision = self.selector.select([candidate("2024", 99), candidate("17", 90)])

        self.assertEqual(decision, accepted(candidate("17", 90)))

    def test_year_is_kept_when_no_qualified_alternative_exists(self):
        self.assertEqual(
            self.selector.select([candidate("2024", 99)]), accepted(candidate("2024", 99))
        )
        self.assertEqual(
            self.selector.select([candidate("2024", 99), candidate("17", 69)]),
            accepted(candidate("2024", 99)),
        )

    def test_year_falls_back_to_tier_two_when_no_clean_candidate_exists(self):
        candidates = [candidate("2024", 99), candidate("24", 90)]

        self.assertEqual(self.selector.select(candidates), accepted(candidates[1]))

    def test_tier_two_candidate_is_kept_without_clean_alternative(self):
        for number in ("2", "20", "21", "22", "23", "24", "25", "26"):
            with self.subTest(number=number):
                self.assertEqual(
                    self.selector.select([candidate(number, 90)]),
                    accepted(candidate(number, 90)),
                )

    def test_lettered_twenty_candidate_is_not_treated_as_suspicious(self):
        lettered_number = candidate("20A", 90)

        self.assertEqual(
            self.selector.select([candidate("20", 99), lettered_number]),
            accepted(lettered_number),
        )

    def test_newly_suspicious_tiers_yield_to_clean_candidates(self):
        for number in ("2", "3001"):
            with self.subTest(number=number):
                self.assertEqual(
                    self.selector.select([candidate(number, 99), candidate("17", 90)]),
                    accepted(candidate("17", 90)),
                )

    def test_vote_ranking_applies_to_clean_replacements(self):
        candidates = [
            candidate("2024", 99, 0),
            candidate("8", 90, 1),
            candidate("8", 90, 2),
            candidate("12", 90, 3),
        ]

        self.assertEqual(self.selector.select(candidates), accepted(candidates[1]))

    def test_repeated_confident_reads_break_confidence_ties(self):
        decision = self.selector.select(
            [
                candidate("8", 90, 0),
                candidate("8", 90, 5),
                candidate("12", 90, 10),
            ]
        )

        self.assertEqual(decision, accepted(candidate("8", 90, 0)))

    def test_repeated_reads_in_one_image_count_as_votes(self):
        decision = self.selector.select(
            [candidate("8", 90, 0), candidate("8", 90, 0), candidate("12", 90, 0)]
        )

        self.assertEqual(decision, accepted(candidate("8", 90, 0)))

    def test_reads_below_threshold_do_not_vote(self):
        decision = self.selector.select(
            [candidate("8", 90), candidate("8", 69), candidate("12", 90)]
        )

        self.assertEqual(decision, accepted(candidate("12", 90)))

    def test_number_length_breaks_vote_ties(self):
        decision = self.selector.select([candidate("8", 90), candidate("12", 90)])

        self.assertEqual(decision, accepted(candidate("12", 90)))

    def test_below_threshold_is_rejected_with_best_confidence_seen(self):
        best = candidate("12", 69)

        self.assertEqual(
            self.selector.select([candidate("8", 60), best]), Decision(best, accepted=False)
        )
        self.assertFalse(self.selector.should_stop([best]))

    def test_image_without_text_is_rejected(self):
        empty = candidate("", 0)

        self.assertEqual(self.selector.select([empty]), Decision(empty, accepted=False))

    def test_empty_candidates_have_no_decision(self):
        self.assertIsNone(self.selector.select([]))
        self.assertFalse(self.selector.should_stop([]))

    def test_suspicious_candidates_never_stop_the_sweep(self):
        tier_2 = ("2", "20", "21", "22", "23", "24", "25", "26")
        year_like = ("202", "1900", "1999", "2000", "2024", "2099", "3000", "3001")
        for number in tier_2 + year_like:
            with self.subTest(number=number):
                self.assertFalse(self.selector.should_stop([candidate(number, 99)]))

    def test_clean_confident_candidate_stops_with_same_final_winner(self):
        candidates = [candidate("8", 88), candidate("17", 90)]

        self.assertTrue(self.selector.should_stop(candidates))
        self.assertEqual(self.selector.select(candidates), accepted(candidates[-1]))

    def test_every_early_stop_candidate_is_the_accepted_final_selection(self):
        numbers = ("2", "8", "17", "20", "23", "202", "2024", "1999", "3001")
        confidences = (60, 90, 99)
        for first in numbers:
            for second in numbers:
                for first_confidence in confidences:
                    for second_confidence in confidences:
                        candidates = [
                            candidate(first, first_confidence, 0),
                            candidate(second, second_confidence, 5),
                        ]
                        if self.selector.should_stop(candidates):
                            self.assertEqual(
                                self.selector.select(candidates),
                                accepted(self.selector.best(candidates)),
                            )


class AgreementSelectorTests(unittest.TestCase):
    def setUp(self):
        self.selector = AgreementSelector(confidence_threshold=70)

    def test_single_view_below_exception_confidence_is_rejected(self):
        decision = self.selector.select([candidate("17", 98)])

        self.assertEqual(decision, Decision(candidate("17", 98), accepted=False))

    def test_two_independent_views_agreeing_are_accepted(self):
        result = self.selector.select([candidate("17", 80, -10), candidate("17", 85, 10)])

        self.assertEqual(result, accepted(candidate("17", 85, 10)))

    def test_single_view_exception_requires_high_confidence_and_clean_number(self):
        self.assertEqual(self.selector.select([candidate("17", 99)]), accepted(candidate("17", 99)))
        self.assertEqual(
            self.selector.select([candidate("2024", 99)]),
            Decision(candidate("2024", 99), accepted=False),
        )

    def test_equal_support_and_confidence_prefers_smaller_heading_offset(self):
        result = self.selector.select([candidate("12", 90, 20), candidate("14", 90, 5)])

        self.assertEqual(result, Decision(candidate("14", 90, 5), accepted=False))

    def test_disabled_single_view_exception_requires_agreement(self):
        selector = AgreementSelector(70, single_view_confidence=None)

        self.assertEqual(
            selector.select([candidate("17", 100)]), Decision(candidate("17", 100), accepted=False)
        )
        self.assertEqual(
            selector.select([candidate("17", 90, -10), candidate("17", 100, 10)]),
            accepted(candidate("17", 100, 10)),
        )

    def test_invalid_agreement_limits_are_rejected(self):
        with self.assertRaises(ValueError):
            AgreementSelector(70, min_views=0)
        with self.assertRaises(ValueError):
            AgreementSelector(70, single_view_confidence=101)


if __name__ == "__main__":
    unittest.main()
