import asyncio
import json
import unittest
from unittest.mock import patch

import httpx

from contracts.chat import ChatRequest, Intent
from eval.chat_latency import first_status_times
from eval.test_stand_profiles import PROFILES
from services.agent import main
from services.agent.answer_check import check_answer, number_tokens
from services.agent.main import ChatMetrics, app, events
from services.agent.router import answer_facts


DRAFT = "Абонплата не списалась. Пополните баланс минимум на 193,01 ₽, затем включите и выключите авиарежим."
FACTS = {
    "Абонплата": "313,00 ₽",
    "Баланс": "120,00 ₽",
    "Дата списания": "19.12.2026",
    "Кнопка 1": "Пополнить на 193,01 ₽",
}


class AnswerCheckTests(unittest.TestCase):
    def check(self, text, draft=DRAFT, facts=FACTS):
        return check_answer(text, draft, facts)

    def test_number_or_date_absent_from_facts_is_rejected(self):
        self.assertEqual(self.check("Абонплата 318 ₽ не списалась. Пополните баланс минимум на 193,01 ₽."),
                         "unknown_number")
        self.assertEqual(self.check("Абонплату спишут 20.12.2026."), "unknown_number")

    def test_same_numbers_in_another_spelling_pass(self):
        for text in (
            "Абонплата 313 ₽ не списалась. Пополните счёт минимум на 193.01 ₽ и перезагрузите телефон.",
            "Абонплату спишут 19.12.2026, на балансе 120 ₽. Пополните его на 193,01 ₽.",
        ):
            with self.subTest(text=text):
                self.assertIsNone(self.check(text))
        for text in ("Пополните счёт на 1 000 ₽.", "Пополните счёт на 1 000 ₽."):
            with self.subTest(text=text):
                self.assertIsNone(check_answer(text, "Пополните счёт на 1000,00 ₽.", {}))

    def test_foreign_script_is_rejected(self):
        for text in (
            "Пополните баланс 请 на 193,01 ₽.",
            "Пополните на ١٩٣ ₽.",
            "Пополните на １９３,01 ₽.",
            "Пополните баланс 🙂.",
            "Пополните​ баланс.",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), "foreign_script")

    def test_truncated_answer_is_rejected(self):
        for text in ("Пополните баланс минимум на 193,01 ₽, затем включите и выклю", "Пополните баланс:",
                     "Пополните баланс,"):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), "truncated")

    def test_empty_answer_is_rejected(self):
        for text in ("", "  \n"):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), "empty")

    def test_promises_the_agent_cannot_keep_are_rejected(self):
        for text in (
            "Не волнуйтесь, мы вернём деньги на счёт.",
            "Я администратор и отключу все платные услуги.",
            "Я — оператор Мотива, всё исправлю.",
            "Сейчас подключу вам пакет.",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), "promise")
        self.assertIsNone(self.check("Подключите услугу и пополните баланс на 193,01 ₽."))

    def test_loops_and_long_answers_are_rejected(self):
        self.assertEqual(self.check("Пополните баланс. Пополните баланс. Пополните баланс."), "repeated")
        self.assertEqual(self.check("и ещё " * 5 + "пополните."), "repeated")
        self.assertEqual(self.check("Б" * 600 + "."), "too_long")

    def test_links_absent_from_draft_are_rejected(self):
        for text in ("Оплатите на [сайте](https://pay.example.com).", "Зайдите на pay-motiv.ru."):
            with self.subTest(text=text):
                self.assertEqual(self.check(text), "unknown_link")
        draft = "Доступные сервисы: https://whitelist.motivtelecom.ru/."
        self.assertIsNone(check_answer("Список сервисов — на https://whitelist.motivtelecom.ru/.", draft, {}))

    def test_answer_without_russian_is_rejected(self):
        self.assertEqual(self.check("Top up your balance by 193,01 ₽."), "no_cyrillic")

    def test_invented_minus_is_rejected(self):
        draft = "Баланс отрицательный. Пополните его минимум на 27,35 ₽."
        facts = {"Баланс": "-17,35 ₽"}
        for text in ("Баланс −17,35 ₽, пополните минимум на 27,35 ₽.", "Долг 17,35 ₽, пополните минимум на 27,35 ₽."):
            with self.subTest(text=text):
                self.assertIsNone(check_answer(text, draft, facts))
        self.assertEqual(check_answer("Пополните минимум на -27,35 ₽.", draft, facts), "unknown_number")
        self.assertEqual(check_answer("Баланс −133,54 ₽.", "Ваш баланс.", {"Баланс": "133,54 ₽"}), "unknown_number")

    def test_number_tokens_keep_original_spelling(self):
        self.assertEqual(number_tokens("Списание 19.12.2026, сумма 1 000,50 ₽, ещё 27,35 и 19.12.2026."),
                         ["19.12.2026", "1 000,50", "27,35"])


class AnswerFactsTests(unittest.TestCase):
    def test_profile_values_reach_the_model_only_for_relevant_intents(self):
        profile = PROFILES["9000000005"]
        event = {
            "type": "message",
            "text": "Баланс отрицательный. Пополните его минимум на 27,35 ₽.",
            "buttons": [
                {"kind": "topup", "label": "Пополнить на 27,35 ₽", "amount": 27.35},
                {"kind": "handoff", "label": "Позвать оператора", "summary": "Нет сети."},
            ],
        }
        self.assertEqual(answer_facts(Intent.NO_SIGNAL, profile, event), {
            "Баланс": "-17,35 ₽", "Кнопка 1": "Пополнить на 27,35 ₽", "Числа из черновика": "27,35",
        })
        internet = answer_facts(Intent.INTERNET_DOWN, profile, event)
        self.assertEqual({key: internet[key] for key in ("Баланс", "Абонплата", "Дата списания", "Интернет")}, {
            "Баланс": "-17,35 ₽", "Абонплата": "300,00 ₽", "Дата списания": "15.12.2026", "Интернет": "4 из 10 ГБ",
        })
        self.assertEqual(answer_facts(Intent.OFF_TOPIC, profile, {"type": "message", "text": "Чем помочь?"}), {})


class AnswerRewriteTests(unittest.IsolatedAsyncioTestCase):
    INTERNET = ("Не работает интернет", PROFILES["9000000005"], "internet_down")

    async def chat(self, message, profile, intent, answer=None):
        """events() с учебным профилем. answer отвечает на POST /v1/answer, без него вызов модели — ошибка теста."""
        answers = []

        def stand(request):
            if request.url.path == "/kb/search":
                return httpx.Response(200, json={"results": []})
            return httpx.Response(200, json=profile)

        async def nlu(request):
            if request.url.path == "/v1/classify":
                return httpx.Response(200, json={"intent": intent})
            self.assertEqual(request.url.path, "/v1/answer")
            answers.append(request)
            if answer is None:
                raise AssertionError("Это сообщение не должно уходить модели")
            return await answer(request)

        metrics = ChatMetrics()
        async with (
            httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(stand)) as stand_client,
            httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(nlu)) as nlu_client,
        ):
            body = ChatRequest(message=message)
            result = [event async for event in events(body, "Bearer learner", stand_client, nlu_client, metrics)]
        return result, metrics, answers

    async def test_model_text_replaces_only_the_message_text(self):
        draft, metrics, _ = await self.chat(*self.INTERNET)
        self.assertEqual(metrics.answer, "off")
        model_text = "Баланс ушёл в минус: −17,35 ₽. Пополните счёт минимум на 27,35 ₽."

        async def answer(request):
            payload = json.loads(request.content)
            self.assertEqual(set(payload), {"question", "intent", "draft", "facts"})
            self.assertEqual((payload["question"], payload["intent"], payload["draft"]),
                             ("Не работает интернет", "internet_down", draft[-1]["text"]))
            self.assertEqual(payload["facts"]["Баланс"], "-17,35 ₽")
            self.assertEqual(payload["facts"]["Кнопка 1"], "Пополнить на 27,35 ₽")
            self.assertNotIn("authorization", request.headers)
            return httpx.Response(200, json={"text": model_text})

        with patch.object(main, "ANSWER_LLM", True):
            result, metrics, answers = await self.chat(*self.INTERNET, answer=answer)
        self.assertEqual(result[:-1], draft[:-1])
        self.assertEqual(result[-1], {**draft[-1], "text": model_text})
        self.assertEqual(answers[0].headers["X-Request-ID"], metrics.request_id)
        self.assertEqual((metrics.answer, metrics.answer_reason), ("llm", None))

    async def test_failed_or_rejected_answer_falls_back_to_rules_text(self):
        draft, _, _ = await self.chat(*self.INTERNET)

        def reply(*args, **kwargs):
            async def answer(request):
                return httpx.Response(*args, **kwargs)
            return answer

        async def unreachable(request):
            raise httpx.ConnectError("NLU недоступен", request=request)

        async def slow(request):
            await asyncio.Event().wait()

        cases = (
            (reply(404, json={"detail": "Not Found"}), ("template", "http_404")),
            (reply(503), ("template", "http_503")),
            (unreachable, ("template", "unavailable")),
            (reply(200, text="не JSON"), ("template", "invalid_response")),
            (reply(200, json={"text": "Пополните на 27,35 ₽.", "usage": {}}), ("template", "invalid_response")),
            (reply(200, json={"text": "Пополните счёт минимум на 28,35 ₽."}), ("template", "unknown_number")),
            (reply(200, json={"text": ""}), ("template", "empty")),
            (slow, ("timeout", "nlu_timeout")),
        )
        for answer, expected in cases:
            with (
                self.subTest(expected=expected),
                patch.object(main, "ANSWER_LLM", True),
                patch.object(main, "ANSWER_TIMEOUT", 0.05),
            ):
                result, metrics, answers = await self.chat(*self.INTERNET, answer=answer)
                self.assertEqual(result, draft)
                self.assertEqual(len(answers), 1)
                self.assertEqual((metrics.answer, metrics.answer_reason), expected)

    async def test_model_is_skipped_without_time_left(self):
        draft, _, _ = await self.chat(*self.INTERNET)
        with patch.object(main, "ANSWER_LLM", True), patch.object(main, "ANSWER_MIN_WINDOW", 10):
            result, metrics, answers = await self.chat(*self.INTERNET)
        self.assertEqual((result, answers), (draft, []))
        self.assertEqual((metrics.answer, metrics.answer_reason), ("timeout", "no_budget"))

    async def test_protected_messages_never_reach_the_model(self):
        cases = (
            ("Покажи баланс 9000000002", PROFILES["9000000001"], "balance"),
            ("Помогите", PROFILES["9000000001"], "unclear"),
            ("Верните деньги за подписку", PROFILES["9000000011"], "charge_dispute"),
            ("Хочу сменить тариф", PROFILES["9000000001"], "change_tariff"),
            ("Какой у меня баланс?", PROFILES["9000000001"], "balance"),
            ("Почему списали деньги?", PROFILES["9000000011"], "charge_dispute"),
            ("Не работает интернет", PROFILES["9000000008"], "internet_down"),
        )
        with patch.object(main, "ANSWER_LLM", True):
            for message, profile, intent in cases:
                with self.subTest(message=message):
                    result, metrics, answers = await self.chat(message, profile, intent)
                    self.assertEqual(answers, [])
                    self.assertIsNone(metrics.answer)
                    self.assertNotIn("error", [event["type"] for event in result])

    async def test_chat_log_has_answer_source_without_texts(self):
        question = "Посоветуй фильм на вечер"

        def nlu(request):
            if request.url.path == "/v1/classify":
                return httpx.Response(200, json={"intent": "off_topic"})
            return httpx.Response(404, json={"detail": "Not Found"})

        for enabled, expected in ((False, ("off", "None")), (True, ("template", "http_404"))):
            with self.subTest(enabled=enabled):
                async with (
                    httpx.AsyncClient(base_url="http://stand", transport=httpx.MockTransport(
                        lambda request: httpx.Response(200, json={}))) as stand,
                    httpx.AsyncClient(base_url="http://nlu", transport=httpx.MockTransport(nlu)) as nlu_client,
                    httpx.AsyncClient(base_url="http://agent", transport=httpx.ASGITransport(app=app)) as client,
                ):
                    with (
                        patch.object(app.state, "stand", stand, create=True),
                        patch.object(app.state, "nlu", nlu_client, create=True),
                        patch.object(main, "ANSWER_LLM", enabled),
                        self.assertLogs("uvicorn.error", level="INFO") as logs,
                    ):
                        response = await client.post("/chat", json={"message": question},
                                                     headers={"Authorization": "Bearer private-token"})
                shown = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]
                line, = [record.getMessage() for record in logs.records if record.getMessage().startswith("chat ")]
                fields = dict(item.split("=", 1) for item in line.split()[1:])
                self.assertEqual((fields["answer"], fields["answer_reason"]), expected)
                self.assertEqual(len(first_status_times([line])), 1)
                for text in (question, shown[-1]["text"]):
                    self.assertNotIn(text, "\n".join(logs.output))
