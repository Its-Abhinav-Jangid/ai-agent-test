import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pydantic import ValidationError

import main
from answer_schema import (
    DEFAULT_DISCLAIMER,
    DiscoveryAnswer,
    SchemeCard,
    StructuredAnswerError,
    TokenUsage,
    answer_to_text,
    attach_usage,
    fallback_answer,
    parse_structured_answer,
)


def make_scheme(**overrides):
    scheme = {
        "name": "Test Scholarship",
        "short_title": "TS",
        "scheme_id": "abc123456",
        "slug": "test-scholarship",
        "level": "Central",
        "scheme_for": "Individual",
        "categories": ["Education & Learning"],
        "myscheme_url": "https://www.myscheme.gov.in/schemes/test-scholarship",
        "why_it_may_fit": "Matches your Class 10 status.",
        "benefits": ["Rs 5,000 per year"],
        "eligibility": ["Class 10 student", "Family income under Rs 2 lakh"],
        "missing_information": ["Annual family income"],
        "required_documents": ["Aadhaar card"],
        "documents_note": "",
        "application_mode": "Online",
        "application_steps": ["Apply on the National Scholarship Portal"],
        "faqs": [
            {"question": "Who is eligible?", "answer": "Class 10 students."}
        ],
        "faqs_note": "",
        "news": [
            {
                "title": "Deadline extended",
                "summary": "New last date is 31 March.",
                "published_at": "2026-12-20",
                "url": "https://www.myscheme.gov.in/schemes/test-scholarship",
            }
        ],
        "news_note": "",
        "source_notes": [],
        "sources": [
            {
                "label": "MyScheme scheme details",
                "url": "https://www.myscheme.gov.in/schemes/test-scholarship",
                "endpoint": (
                    "https://www.myscheme.gov.in/api/apisetu/schemes"
                    "?slug=test-scholarship&lang=en"
                ),
                "retrieved_at": "2026-12-26T12:00:00Z",
            }
        ],
    }
    scheme.update(overrides)
    return scheme


def make_answer(**overrides):
    answer = {
        "summary": "You may qualify for the Test Scholarship.",
        "schemes": [make_scheme()],
        "next_steps": ["Check the official portal."],
        "notes": [],
        "additional_sources": [],
        "disclaimer": DEFAULT_DISCLAIMER,
    }
    answer.update(overrides)
    return answer


class ParseTests(unittest.TestCase):
    def test_parses_valid_json(self):
        parsed = parse_structured_answer(json.dumps(make_answer()))
        self.assertEqual(parsed["schemes"][0]["name"], "Test Scholarship")
        self.assertEqual(parsed["summary"], "You may qualify for the Test Scholarship.")

    def test_every_scheme_has_the_same_fields(self):
        parsed = parse_structured_answer(json.dumps(make_answer()))
        self.assertEqual(
            set(parsed["schemes"][0].keys()), set(SchemeCard.model_fields)
        )
        self.assertEqual(set(parsed.keys()), set(DiscoveryAnswer.model_fields))

    def test_parses_fenced_json_and_surrounding_text(self):
        raw = "Here you go:\n```json\n" + json.dumps(make_answer()) + "\n```\n"
        parsed = parse_structured_answer(raw)
        self.assertEqual(len(parsed["schemes"]), 1)

    def test_rejects_missing_scheme_field(self):
        answer = make_answer()
        del answer["schemes"][0]["benefits"]
        with self.assertRaises(StructuredAnswerError):
            parse_structured_answer(json.dumps(answer))

    def test_rejects_empty_or_non_json(self):
        with self.assertRaises(StructuredAnswerError):
            parse_structured_answer("")
        with self.assertRaises(StructuredAnswerError):
            parse_structured_answer("Just some prose, no object here.")

    def test_fallback_is_valid_schema(self):
        result = fallback_answer("Plain text answer")
        self.assertEqual(result["summary"], "Plain text answer")
        self.assertEqual(result["schemes"], [])
        self.assertEqual(set(result.keys()), set(DiscoveryAnswer.model_fields))
        self.assertTrue(result["notes"])


def make_usage():
    return {
        "input_tokens": 1920,
        "output_tokens": 260,
        "total_tokens": 2180,
        "llm_calls": 4,
        "stages": {
            "planner": {
                "input_tokens": 120,
                "output_tokens": 20,
                "total_tokens": 140,
                "calls": 1,
            },
            "executor": {
                "input_tokens": 900,
                "output_tokens": 140,
                "total_tokens": 1040,
                "calls": 2,
            },
            "synthesizer": {
                "input_tokens": 900,
                "output_tokens": 100,
                "total_tokens": 1000,
                "calls": 1,
            },
        },
    }


def usage_response(prompt, candidates, total):
    return SimpleNamespace(
        usage_metadata=SimpleNamespace(
            prompt_token_count=prompt,
            candidates_token_count=candidates,
            total_token_count=total,
        )
    )


class TokenUsageTests(unittest.TestCase):
    def test_attach_usage_validates_and_adds_stats(self):
        answer = parse_structured_answer(json.dumps(make_answer()))
        attached = attach_usage(answer, make_usage())
        self.assertIs(attached, answer)
        usage = TokenUsage.model_validate(attached["usage"])
        self.assertEqual(usage.total_tokens, 2180)
        self.assertEqual(usage.stages["executor"].calls, 2)

    def test_attach_usage_rejects_non_numeric_stats(self):
        answer = parse_structured_answer(json.dumps(make_answer()))
        with self.assertRaises(ValidationError):
            attach_usage(answer, {"input_tokens": "lots"})

    def test_log_usage_aggregates_into_tracker_by_stage(self):
        tracker = main.UsageTracker()
        main.log_usage(usage_response(400, 60, 460), "agent step 1", tracker)
        main.log_usage(usage_response(500, 80, 580), "agent step 2", tracker)
        main.log_usage(usage_response(120, 20, 140), "planner", tracker)
        data = tracker.to_dict()
        self.assertEqual(data["input_tokens"], 1020)
        self.assertEqual(data["output_tokens"], 160)
        self.assertEqual(data["total_tokens"], 1180)
        self.assertEqual(data["llm_calls"], 3)
        self.assertEqual(data["stages"]["executor"]["calls"], 2)
        self.assertEqual(data["stages"]["executor"]["input_tokens"], 900)
        self.assertEqual(data["stages"]["planner"]["total_tokens"], 140)
        self.assertNotIn("agent step 1", data["stages"])

    def test_log_usage_falls_back_to_prompt_plus_candidates(self):
        tracker = main.UsageTracker()
        main.log_usage(usage_response(100, 25, None), "synthesizer", tracker)
        data = tracker.to_dict()
        self.assertEqual(data["total_tokens"], 125)
        self.assertEqual(data["stages"]["synthesizer"]["total_tokens"], 125)


class TextRenderingTests(unittest.TestCase):
    def test_answer_to_text_includes_scheme_and_sources(self):
        answer = parse_structured_answer(json.dumps(make_answer()))
        text = answer_to_text(answer)
        self.assertIn("## 1. Test Scholarship (TS)", text)
        self.assertIn("Scheme ID: abc123456", text)
        self.assertIn("**Key benefits**", text)
        self.assertIn("- Rs 5,000 per year", text)
        self.assertIn("**Sources**", text)
        self.assertIn(
            "https://www.myscheme.gov.in/api/apisetu/schemes?slug=test-scholarship&lang=en",
            text,
        )
        self.assertIn("2026-12-26T12:00:00Z", text)
        self.assertIn(DEFAULT_DISCLAIMER, text)

    def test_answer_to_text_includes_token_usage(self):
        answer = attach_usage(
            parse_structured_answer(json.dumps(make_answer())), make_usage()
        )
        text = answer_to_text(answer)
        self.assertIn(
            "Token usage: input=1920 · output=260 · total=2180 · model calls=4",
            text,
        )
        self.assertIn("planner 140 tokens", text)
        self.assertIn("executor 1040 tokens", text)
        self.assertIn("synthesizer 1000 tokens", text)

    def test_answer_to_text_omits_usage_when_absent(self):
        text = answer_to_text(parse_structured_answer(json.dumps(make_answer())))
        self.assertNotIn("Token usage:", text)


class FakeResponse:
    def __init__(self, text):
        self.text = text
        self.usage_metadata = None


def make_config():
    return main.Config(
        gemini_api_key=None,
        exa_api_key=None,
        myscheme_api_key=None,
        model="test-model",
        exa_url="https://mcp.exa.ai/mcp",
        myscheme_mcp_url=None,
    )


class SynthesizeTests(unittest.IsolatedAsyncioTestCase):
    async def test_requests_structured_output_and_returns_dict(self):
        calls = []

        async def fake_generate(client, *, model, contents, config):
            calls.append((model, contents, config))
            return FakeResponse(json.dumps(make_answer()))

        task = SimpleNamespace(id=1, description="Find schemes")
        with patch.object(main, "generate_content_with_retry", new=fake_generate):
            answer = await main.synthesize_answer(
                object(), make_config(), "I am a Class 10 student.", [(task, "Result")]
            )

        self.assertEqual(len(calls), 1)
        generation_config = calls[0][2]
        self.assertEqual(generation_config.response_mime_type, "application/json")
        self.assertIs(generation_config.response_schema, DiscoveryAnswer)
        self.assertEqual(answer["schemes"][0]["name"], "Test Scholarship")

    async def test_retries_once_after_invalid_json(self):
        responses = [FakeResponse("not json"), FakeResponse(json.dumps(make_answer()))]
        calls = []

        async def fake_generate(client, *, model, contents, config):
            calls.append(contents)
            return responses[len(calls) - 1]

        task = SimpleNamespace(id=1, description="Find schemes")
        with self.assertLogs("scheme_saathi", level="WARNING"):
            with patch.object(main, "generate_content_with_retry", new=fake_generate):
                answer = await main.synthesize_answer(
                    object(), make_config(), "I am a Class 10 student.", [(task, "Result")]
                )

        self.assertEqual(len(calls), 2)
        self.assertIn("Return only the JSON object", calls[1])
        self.assertEqual(answer["schemes"][0]["name"], "Test Scholarship")

    async def test_falls_back_to_valid_object_after_repeated_failure(self):
        async def fake_generate(client, *, model, contents, config):
            return FakeResponse("Plain text fallback")

        task = SimpleNamespace(id=1, description="Find schemes")
        with self.assertLogs("scheme_saathi", level="WARNING"):
            with patch.object(main, "generate_content_with_retry", new=fake_generate):
                answer = await main.synthesize_answer(
                    object(), make_config(), "I am a Class 10 student.", [(task, "Result")]
                )

        self.assertEqual(answer["summary"], "Plain text fallback")
        self.assertEqual(answer["schemes"], [])
        self.assertEqual(set(answer.keys()), set(DiscoveryAnswer.model_fields))

    async def test_run_agent_attaches_token_usage(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def fake_myscheme_session(config):
            yield object()

        async def fake_load_tools(sessions):
            return main.MCPToolRegistry(declarations=[], sessions={})

        async def fake_create_plan(
            client, config, history, user_request, usage=None
        ):
            main.log_usage(usage_response(120, 20, 140), "planner", usage)
            return [
                SimpleNamespace(
                    id=1, description="Find schemes", status="pending"
                )
            ]

        async def fake_agent_loop(
            client, config, tools, contents, max_steps=8, usage=None
        ):
            main.log_usage(usage_response(400, 60, 460), "agent step 1", usage)
            main.log_usage(usage_response(500, 80, 580), "agent step 2", usage)
            return "Task result"

        async def fake_synthesize(
            client, config, user_request, results, usage=None
        ):
            main.log_usage(usage_response(900, 100, 1000), "synthesizer", usage)
            return parse_structured_answer(json.dumps(make_answer()))

        with self.assertLogs("scheme_saathi", level="WARNING"):
            with patch.object(
                main, "open_myscheme_session", new=fake_myscheme_session
            ), patch.object(main, "load_mcp_tools", new=fake_load_tools), patch.object(
                main, "create_plan", new=fake_create_plan
            ), patch.object(
                main, "run_agent_loop", new=fake_agent_loop
            ), patch.object(
                main, "synthesize_answer", new=fake_synthesize
            ):
                answer = await main.run_agent(
                    object(), make_config(), [], "Find schemes"
                )

        usage = answer["usage"]
        self.assertEqual(usage["input_tokens"], 1920)
        self.assertEqual(usage["output_tokens"], 260)
        self.assertEqual(usage["total_tokens"], 2180)
        self.assertEqual(usage["llm_calls"], 4)
        self.assertEqual(usage["stages"]["executor"]["calls"], 2)
        self.assertEqual(usage["stages"]["executor"]["total_tokens"], 1040)
        self.assertEqual(usage["stages"]["synthesizer"]["total_tokens"], 1000)
        self.assertEqual(
            set(answer.keys()), set(DiscoveryAnswer.model_fields) | {"usage"}
        )


if __name__ == "__main__":
    unittest.main()
