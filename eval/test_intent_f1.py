import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import httpx

from eval.intent_f1 import load, macro_f1, predict_remote, report, to_id


class IntentEvalTests(unittest.TestCase):
    def test_dataset_covers_all_sixteen_classes(self):
        rows = load()
        self.assertEqual(len(rows), 150)
        self.assertEqual({int(row["intent_id"]) for row in rows}, set(range(16)))
        for row in rows:
            expected = 0 if row["intent"] == "none" else to_id(row["intent"])
            self.assertEqual(expected, int(row["intent_id"]), row["id"])

    def test_off_topic_unclear_and_other_support_count_as_zero(self):
        for label in ("off_topic", "unclear", "other_support"):
            self.assertEqual(to_id(label), 0)

    def test_technical_error_on_class_zero_counts_as_missed(self):
        for technical in (None, "error", "unknown", []):
            self.assertIsNone(to_id(technical))
        output = io.StringIO()
        with redirect_stdout(output):
            score = report([{"id": "row", "intent_id": 0}], [None], show_errors=True)
        self.assertEqual(score, 0)
        self.assertIn("technical_errors=1", output.getvalue())
        self.assertIn("accuracy=0.000", output.getvalue())

    def test_macro_f1_matches_hand_calculation(self):
        score, per_class = macro_f1([1, 1, 0, 2], [1, 0, 0, 2])
        self.assertAlmostEqual(per_class[1], 2 / 3)
        self.assertAlmostEqual(per_class[0], 2 / 3)
        self.assertAlmostEqual(per_class[2], 1.0)
        self.assertAlmostEqual(score, (2 / 3 + 2 / 3 + 1.0) / 16)


class RemoteIntentEvalTests(unittest.IsolatedAsyncioTestCase):
    async def test_remote_errors_are_never_class_zero(self):
        def respond(request):
            match request.headers["X-Request-ID"]:
                case "eval-0":
                    return httpx.Response(200, json={"intent": "unclear"})
                case "eval-1":
                    return httpx.Response(503)
                case "eval-2":
                    raise httpx.ReadTimeout("test")
                case "eval-3":
                    return httpx.Response(200, json=["unclear"])
                case _:
                    return httpx.Response(200, json={"intent": "unknown"})

        client = httpx.AsyncClient(base_url="http://nlu.test", transport=httpx.MockTransport(respond))
        with patch("httpx.AsyncClient", return_value=client):
            predictions, times = await predict_remote([{"id": i, "text": "тест"} for i in range(5)],
                                                      "http://nlu.test", 2)
        self.assertEqual(predictions, ["unclear", None, None, None, None])
        self.assertEqual(len(times), 5)

    async def test_invalid_model_output_is_an_error_even_when_nlu_returns_unclear(self):
        from services.nlu.main import app

        def provider(_):
            return httpx.Response(200, json={"choices": [{"message": {"content": "unknown_intent"}}]})

        with patch.dict("os.environ", {"LLM_BASE_URL": "http://model.test/v1", "LLM_MODEL": "test"}):
            async with (app.router.lifespan_context(app),
                        httpx.AsyncClient(transport=httpx.MockTransport(provider),
                                          base_url="http://model.test/v1") as model):
                client = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://nlu.test")
                with patch.object(app.state, "client", model), patch("httpx.AsyncClient", return_value=client):
                    pred, _ = await predict_remote([{"id": 0, "text": "Расскажи анекдот"}], "http://nlu.test", 1)
        self.assertEqual(pred, [None])
