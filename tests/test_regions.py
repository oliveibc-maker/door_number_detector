import unittest

from door_number_detector.core.candidate_selection import Candidate
from door_number_detector.core.guided import OCRObservation
from door_number_detector.core.regions import propose_regions


def _observation(identifier, text, box, candidate=None):
    return OCRObservation(identifier, candidate=candidate, text=text, box=box)


class RegionProposalTests(unittest.TestCase):
    def test_excludes_watermark_strip_and_watermark_text(self):
        observations = [
            _observation("strip", "24", (0.2, 0.95, 0.1, 0.02), Candidate("24", 90)),
            _observation("text", "2023 Google", (0.2, 0.2, 0.2, 0.1)),
            _observation("door", "24", (0.4, 0.4, 0.1, 0.1), Candidate("24", 90)),
        ]
        self.assertEqual(propose_regions(observations), ((0.4, 0.4, 0.1, 0.1),))

    def test_ranks_number_candidates_then_digit_text_then_short_text(self):
        observations = [
            _observation("short", "APT", (0.1, 0.1, 0.1, 0.1)),
            _observation("digits", "12?", (0.3, 0.3, 0.1, 0.1)),
            _observation("candidate", "12", (0.6, 0.6, 0.1, 0.1), Candidate("12", 80)),
        ]
        self.assertEqual(
            propose_regions(observations),
            ((0.6, 0.6, 0.1, 0.1), (0.3, 0.3, 0.1, 0.1), (0.1, 0.1, 0.1, 0.1)),
        )

    def test_merges_nearby_number_and_letter_boxes(self):
        observations = [
            _observation("number", "12", (0.4, 0.4, 0.08, 0.06), Candidate("12", 90)),
            _observation("suffix", "A", (0.49, 0.4, 0.03, 0.06)),
        ]
        self.assertEqual(propose_regions(observations), ((0.4, 0.4, 0.12, 0.06),))

    def test_deduplicates_boxes_and_applies_limit(self):
        observations = [
            _observation("first", "12", (0.1, 0.1, 0.1, 0.1), Candidate("12", 90)),
            _observation("duplicate", "12", (0.1, 0.1, 0.1, 0.1), Candidate("12", 90)),
            _observation("other", "14", (0.7, 0.7, 0.1, 0.1), Candidate("14", 90)),
        ]
        self.assertEqual(propose_regions(observations, limit=1), ((0.1, 0.1, 0.1, 0.1),))

    def test_empty_input_and_zero_limit(self):
        self.assertEqual(propose_regions([]), ())
        self.assertEqual(
            propose_regions([_observation("one", "12", (0.2, 0.2, 0.1, 0.1))], limit=0),
            (),
        )


if __name__ == "__main__":
    unittest.main()
