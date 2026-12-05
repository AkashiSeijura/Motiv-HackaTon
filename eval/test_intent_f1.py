import unittest

from eval.intent_f1 import TO_ID, load, macro_f1, to_id


class IntentEvalTests(unittest.TestCase):
    def test_dataset_covers_all_sixteen_classes(self):
        rows = load()
        self.assertEqual(len(rows), 150)
        self.assertEqual({int(row["intent_id"]) for row in rows}, set(range(16)))
        for row in rows:
            expected = TO_ID.get(row["intent"], 0)
            self.assertEqual(expected, int(row["intent_id"]), row["id"])

    def test_off_topic_unclear_and_other_support_count_as_zero(self):
        for label in ("off_topic", "unclear", "other_support", "error", None):
            self.assertEqual(to_id(label), 0)

    def test_macro_f1_matches_hand_calculation(self):
        score, per_class = macro_f1([1, 1, 0, 2], [1, 0, 0, 2])
        self.assertAlmostEqual(per_class[1], 2 / 3)
        self.assertAlmostEqual(per_class[0], 2 / 3)
        self.assertAlmostEqual(per_class[2], 1.0)
        self.assertAlmostEqual(score, (2 / 3 + 2 / 3 + 1.0) / 16)
