import unittest

import httpx

from platonus_bot.formatters import format_grade_changes
from platonus_bot.models import GradeChange
from platonus_bot.platonus import PlatonusAPIError, PlatonusClient, extract_dated_marks


class JournalMonitorTests(unittest.IsolatedAsyncioTestCase):
    async def test_rate_limit_prevents_the_next_request(self):
        calls = []

        def respond(request):
            calls.append(request.url.path)
            return httpx.Response(429, headers={"Retry-After": "120"})

        client = PlatonusClient("https://example.test", "demo", "demo")
        await client._client.aclose()
        client._client = httpx.AsyncClient(
            base_url="https://example.test", transport=httpx.MockTransport(respond),
        )
        self.addAsyncCleanup(client.close)
        client._token = "test"
        for _ in range(2):
            with self.assertRaises(PlatonusAPIError):
                await client._request_json("GET", "/journal")
        self.assertEqual(calls, ["/journal"])

    async def test_replacement_keeps_identity_and_classifies_the_column(self):
        cell = {"MarkType": 1, "Mark": 80, "MarkDate": {"Year": 2026, "Month": 12, "Day": 11},
                "RatingNumber": 2, "Ordinal": 1}
        group = {"Id": 8, "Name": "ИС-8-Lab", "Marks": {"12": {"Marks": {"11": [cell]}}}}
        original, = extract_dated_marks([group], "ИС", "period", require_complete=True)
        cell["Mark"] = 95
        updated, = extract_dated_marks([group], "ИС", "period", require_complete=True)
        self.assertEqual(original.key, updated.key)
        text = format_grade_changes([GradeChange(updated, original.value)])
        self.assertIn("Лабораторная", text)
        self.assertIn("РК2", text)
        self.assertIn("80 → <b>95</b>", text)
        group["Marks"]["12"]["Marks"]["11"] = None
        with self.assertRaises(PlatonusAPIError):
            extract_dated_marks([group], "ИС", "period", require_complete=True)
