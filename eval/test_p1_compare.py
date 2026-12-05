import unittest

from eval.p1_compare import calibrate, cascade_results, local_candidate, verify_splits


class P1EvaluationTests(unittest.TestCase):
    def test_groups_and_duplicate_text_do_not_cross_splits(self):
        first = {"id": "a", "text": "Баланс?", "group_id": "a", "split": "train"}
        for second in (
            {**first, "id": "b", "split": "test", "text": "Сколько денег на счёте?"},
            {**first, "id": "b", "split": "test", "group_id": "b", "text": " баланс "},
        ):
            with self.subTest(second=second), self.assertRaises(ValueError):
                verify_splits([first, second])

    def test_calibration_requires_independent_groups_and_excludes_errors(self):
        examples = [
            (f"g{i}", "balance", "balance", 0.8) for i in range(5)
        ] + [("g5", "balance", "tariff", 0.7)]
        self.assertEqual(calibrate(examples)["threshold"], 0.8)
        self.assertIsNone(calibrate([("g1", gold, predicted, score)
                                     for _, gold, predicted, score in examples])["threshold"])

    def test_history_multi_topic_and_entity_requests_go_to_the_model(self):
        self.assertEqual(local_candidate("Какой у меня баланс?", [], "balance", 0.9), 0.9)
        for message, history, intent in (
            ("Какой у меня баланс?", [{"role": "user"}], "balance"),
            ("Какой у меня баланс и какой тариф?", [], "balance"),
            ("Какой у меня баланс? А тариф?", [], "balance"),
            ("Почему списали 50 рублей?", [], "charge_dispute"),
            ("Какой у меня баланс?", [], "tariff"),
        ):
            with self.subTest(message=message):
                self.assertIsNone(local_candidate(message, history, intent, 0.9))


    def test_cascade_returns_model_fields_when_history_is_present(self):
        cases = [
            {"id": "a", "message": "Какой у меня баланс?"},
            {"id": "b", "message": "Какой у меня баланс?", "history": [{"role": "user"}]},
        ]
        model = {"classification": {"intent": "balance", "secondary_intent": "tariff"},
                 "elapsed_ms": 1.0, "model": {}}
        tfidf = {"classification": {"intent": "balance"}, "similarity": 0.9,
                 "elapsed_ms": 0.1, "model": None}
        prediction, accepted = cascade_results(
            cases, {"a": model, "b": model}, {"a": tfidf, "b": tfidf},
            {"threshold": 0.8, "precision": 1.0},
        )
        self.assertEqual(accepted, ["a"])
        self.assertEqual(prediction["a"]["classification"], {"intent": "balance", "confidence": 1.0})
        self.assertEqual(prediction["b"]["classification"], model["classification"])
