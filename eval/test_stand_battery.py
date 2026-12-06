import io
import json
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from eval.stand_battery import Case, collect_logs, main


class StandBatteryTests(unittest.TestCase):
    def test_routing_and_first_sse_metrics_are_independent_of_answer_checks(self):
        def chat(token, message, history):
            if message == "Спор":
                return dict(status=200, events=[{"type": "handoff"}], first_event_ms=100,
                            first_answer_ms=700, total_ms=800)
            return dict(status=200, events=[{"type": "status"}, {"type": "message", "text": "Ответ"}],
                        first_event_ms=300, first_answer_ms=900, total_ms=1000)

        cases = [
            Case("test", "спор", "", ["Спор"], [lambda _: (False, "не прошла проверка ответа")],
                 expected_route="handoff"),
            Case("test", "уточнение", "", ["Вопрос"], expected_route="clarification"),
        ]
        stand = SimpleNamespace(login=lambda _: (200, "test-token"), chat=chat)
        output = io.StringIO()
        with (patch("eval.stand_battery.CASES", cases), patch("eval.stand_battery.Stand", return_value=stand),
              patch("eval.stand_battery._password", return_value=""), patch("sys.argv", ["stand_battery"]),
              redirect_stdout(output), self.assertRaises(SystemExit)):
            main()
        summary = json.loads(output.getvalue().split("\n\n")[1].split("\nПервое событие")[0])
        self.assertEqual((summary["routing_samples"], summary["routing_accuracy"]), (2, 0.5))
        self.assertEqual((summary["first_event_ms_p50"], summary["first_event_ms_p95"]), (200, 300))

    def test_multi_turn_cost_counts_unknown_model_calls_and_uses_dialogs(self):
        logs = "\n".join((
            "agent | chat first_status_ms=1 request_id=bat-1",
            "agent | chat first_status_ms=1 request_id=bat-2",
            "nlu | model=test result=valid cost_rub=0.04 request_id=bat-1",
            "nlu | model=test result=valid cost_rub=None request_id=bat-2",
            "nlu | model=test http_status=200 request_id=bat-2",
            "nlu | model=test cost_rub=100 request_id=other-2",
        ))
        with patch("eval.stand_battery.subprocess.run", return_value=SimpleNamespace(stdout=logs)):
            result = collect_logs("now", "bat", dialogs=1)
        self.assertEqual(result["model_calls"], 3)
        self.assertEqual(result["model_calls_unknown_cost"], 2)
        self.assertEqual(result["known_cost_rub_per_dialog"], 0.04)
        self.assertEqual(result["cost_rub_per_chat"], 0.02)
