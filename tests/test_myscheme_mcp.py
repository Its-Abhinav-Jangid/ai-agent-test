import json
import unittest
from unittest.mock import patch

from myscheme_mcp import (
    MySchemeConfig,
    MySchemeError,
    MySchemeService,
    _clean_markdown,
)


def make_service(api_key=None):
    return MySchemeService(
        MySchemeConfig(api_key=api_key, timeout_seconds=1.0)
    )


class MarkdownCleaningTests(unittest.TestCase):
    def test_br_tags_and_entities(self):
        raw = "First line<br>Second line<BR/>Third &amp; fourth\n\n\n\nFifth"
        self.assertEqual(
            _clean_markdown(raw),
            "First line\nSecond line\nThird & fourth\n\nFifth",
        )

    def test_strips_html_tags_and_handles_non_strings(self):
        self.assertEqual(_clean_markdown("<p>Hello <b>world</b></p>"), "Hello world")
        self.assertEqual(_clean_markdown(None), "")
        self.assertEqual(_clean_markdown("   "), "")


class SearchTests(unittest.TestCase):
    def test_normalizes_search_results_and_pagination(self):
        service = make_service()
        payload = {
            "status": "Success",
            "statusCode": 200,
            "data": {
                "summary": {"total": 12},
                "hits": {
                    "page": {
                        "from": 0,
                        "size": 2,
                        "total": 12,
                        "totalPages": 6,
                    },
                    "items": [
                        {
                            "id": "search-record-1",
                            "fields": {
                                "slug": "msk",
                                "schemeName": "Margadeepam Scholarship",
                                "schemeShortTitle": "MSK",
                                "briefDescription": "A <b>scholarship</b><br>for students",
                                "level": "State",
                                "schemeFor": "Individual",
                                "schemeCategory": ["Education & Learning"],
                                "beneficiaryState": ["Kerala"],
                                "nodalDepartmentName": "Directorate of Minority Welfare",
                                "tags": ["Student", "Scholarship"],
                            },
                        }
                    ],
                },
            },
        }
        with patch.object(
            service, "_http_get_json", return_value=(200, payload)
        ) as mock_get:
            result = service.search_schemes("scholarship", limit=2)

        mock_get.assert_called_once()
        self.assertEqual(result["pagination"]["total"], 12)
        self.assertEqual(result["pagination"]["returned"], 1)
        self.assertIn("keyword=scholarship", result["source"]["endpoint"])
        self.assertEqual(result["source"]["authority"], "primary")
        self.assertTrue(result["source"]["retrieved_at"].endswith("Z"))

        item = result["results"][0]
        self.assertEqual(item["slug"], "msk")
        self.assertEqual(item["scheme_name"], "Margadeepam Scholarship")
        self.assertEqual(item["brief_description"], "A scholarship\nfor students")
        self.assertEqual(item["beneficiary_states"], ["Kerala"])
        self.assertEqual(item["page_url"], "https://www.myscheme.gov.in/schemes/msk")
        self.assertNotIn("search-record-1", json.dumps(result))

    def test_rejects_failure_envelope(self):
        service = make_service()
        payload = {
            "status": "Failure",
            "statusCode": 500,
            "error": [{"message": "Upstream error"}],
            "errorDescription": "Request failed",
            "data": "{}",
        }
        with patch.object(service, "_http_get_json", return_value=(200, payload)):
            with self.assertRaises(MySchemeError) as ctx:
                service.search_schemes("scholarship")
        self.assertIn("Upstream error", str(ctx.exception))
        self.assertIn("500", str(ctx.exception))

    def test_rejects_malformed_hits(self):
        service = make_service()
        payload = {"status": "Success", "statusCode": 200, "data": {"hits": []}}
        with patch.object(service, "_http_get_json", return_value=(200, payload)):
            with self.assertRaises(MySchemeError):
                service.search_schemes("scholarship")

    def test_validates_inputs(self):
        service = make_service()
        with self.assertRaises(ValueError):
            service.search_schemes("x", lang="not a language")
        with self.assertRaises(ValueError):
            service.get_scheme_details("not a slug")
        with self.assertRaises(ValueError):
            service.get_scheme_documents("bad id!")


class DetailsTests(unittest.TestCase):
    def test_normalizes_scheme_details_and_preserves_structured_content(self):
        service = make_service()
        payload = {
            "status": "Success",
            "statusCode": 200,
            "data": {
                "_id": "690dbabeedcdf37e5493a27a",
                "slug": "pm-vikas",
                "en": {
                    "basicDetails": {
                        "schemeName": "PM VIKAS",
                        "schemeShortTitle": "PM VIKAS",
                        "level": {"label": "Central", "value": "central"},
                        "schemeCategory": [
                            {"label": "Skills & Employment", "value": "1"}
                        ],
                        "nodalMinistryName": {
                            "label": "Ministry Of Minority Affairs",
                            "value": 521,
                        },
                        "nodalDepartmentName": None,
                        "targetBeneficiaries": [
                            {"label": "Individual", "value": "individual"}
                        ],
                        "dbtScheme": False,
                    },
                    "schemeContent": {
                        "briefDescription": "Brief text.",
                        "detailedDescription_md": "Line one<br>Line &amp; two",
                        "detailedDescription": [
                            {"children": [{"text": "Line one"}]}
                        ],
                        "benefits_md": "Benefit A<br><br>Benefit B",
                        "benefits": [{"children": [{"text": "Benefit A"}]}],
                        "benefitTypes": {
                            "label": "Composite",
                            "value": "composite",
                        },
                        "exclusions": None,
                        "exclusions_md": "<br>\n\n",
                        "references": [
                            {"title": "Portal", "url": "https://example.gov.in"}
                        ],
                        "schemeImageUrl": "",
                    },
                    "eligibilityCriteria": {
                        "eligibilityDescription": [
                            {"children": [{"text": "Age 14+"}]}
                        ],
                        "eligibilityDescription_md": "Age 14+<br>Income limit",
                    },
                    "applicationProcess": [
                        {
                            "mode": "Online",
                            "process": [{"children": [{"text": "Apply online"}]}],
                            "process_md": "Step 1<br>Step 2",
                        }
                    ],
                    "schemeDefinitions": [],
                },
            },
        }
        with patch.object(
            service, "_http_get_json", return_value=(200, payload)
        ):
            details = service.get_scheme_details("pm-vikas")

        self.assertEqual(details["scheme_id"], "690dbabeedcdf37e5493a27a")
        self.assertEqual(details["slug"], "pm-vikas")
        self.assertEqual(details["scheme_name"], "PM VIKAS")
        self.assertEqual(details["level"], "Central")
        self.assertEqual(details["categories"], ["Skills & Employment"])
        self.assertEqual(details["ministry"], "Ministry Of Minority Affairs")
        self.assertEqual(details["target_beneficiaries"], ["Individual"])
        self.assertIs(details["dbt_scheme"], False)

        self.assertEqual(
            details["detailed_description"]["markdown"], "Line one\nLine & two"
        )
        self.assertEqual(
            details["detailed_description"]["structured"],
            [{"children": [{"text": "Line one"}]}],
        )
        self.assertEqual(
            details["benefits"]["markdown"], "Benefit A\n\nBenefit B"
        )
        self.assertEqual(details["benefits"]["types"], "Composite")
        self.assertEqual(
            details["benefits"]["structured"],
            [{"children": [{"text": "Benefit A"}]}],
        )
        self.assertEqual(
            details["eligibility"]["markdown"], "Age 14+\nIncome limit"
        )
        self.assertEqual(
            details["eligibility"]["structured"],
            [{"children": [{"text": "Age 14+"}]}],
        )
        self.assertNotIn("exclusions", details)
        self.assertEqual(
            details["application_process"][0]["mode"], "Online"
        )
        self.assertEqual(
            details["application_process"][0]["markdown"], "Step 1\nStep 2"
        )
        self.assertEqual(
            details["application_process"][0]["structured"],
            [{"children": [{"text": "Apply online"}]}],
        )
        self.assertEqual(
            details["references"],
            [{"title": "Portal", "url": "https://example.gov.in"}],
        )
        source = details["source"]
        self.assertEqual(source["scheme_id"], "690dbabeedcdf37e5493a27a")
        self.assertEqual(source["slug"], "pm-vikas")
        self.assertEqual(
            source["page_url"], "https://www.myscheme.gov.in/schemes/pm-vikas"
        )
        self.assertIn("slug=pm-vikas", source["endpoint"])
        self.assertTrue(source["retrieved_at"].endswith("Z"))


class DocumentsTests(unittest.TestCase):
    def test_returns_cleaned_markdown_and_structured_fields(self):
        service = make_service()
        payload = {
            "status": "Success",
            "statusCode": 200,
            "data": {
                "_id": "doc-record-1",
                "schemeId": "690dbabeedcdf37e5493a27a",
                "en": {
                    "documentsRequired_md": "1) Aadhaar card<br>2) Bank passbook",
                    "documents_required": [
                        {"children": [{"text": "1) Aadhaar card"}], "type": "paragraph"}
                    ],
                },
            },
        }
        with patch.object(service, "_http_get_json", return_value=(200, payload)):
            result = service.get_scheme_documents("690dbabeedcdf37e5493a27a")

        self.assertTrue(result["available"])
        self.assertEqual(result["scheme_id"], "690dbabeedcdf37e5493a27a")
        self.assertEqual(
            result["documents_markdown"], "1) Aadhaar card\n2) Bank passbook"
        )
        self.assertEqual(len(result["documents_structured"]), 1)
        self.assertEqual(result["source"]["scheme_id"], "690dbabeedcdf37e5493a27a")

    def test_failure_is_unavailable_not_empty_documents(self):
        service = make_service()
        payload = {
            "status": "Failure",
            "statusCode": 412,
            "error": [{"message": "Invalid Scheme Id"}],
            "errorDescription": "Input data validation failed",
            "data": "{}",
        }
        with patch.object(service, "_http_get_json", return_value=(200, payload)):
            result = service.get_scheme_documents("not-a-real-id")

        self.assertFalse(result["available"])
        self.assertIn("Invalid Scheme Id", result["reason"])
        self.assertIn("not evidence", result["note"].lower())
        self.assertNotIn("documents_markdown", result)

    def test_network_error_is_unavailable(self):
        service = make_service()
        with patch.object(
            service, "_http_get_json", side_effect=MySchemeError("timed out")
        ):
            result = service.get_scheme_documents("690dbabeedcdf37e5493a27a")
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "timed out")


class FaqsTests(unittest.TestCase):
    def test_returns_faqs_with_markdown_and_structured_answers(self):
        service = make_service()
        payload = {
            "status": "Success",
            "statusCode": 200,
            "data": {
                "_id": "faq-record-1",
                "schemeId": "6a02fb5ef93a81a34ce51eaf",
                "en": {
                    "faqs": [
                        {
                            "question": "What is required?",
                            "answer": [{"children": [{"text": "Answer text"}]}],
                            "answer_md": "Answer text<br>",
                        }
                    ]
                },
            },
        }
        with patch.object(service, "_http_get_json", return_value=(200, payload)):
            result = service.get_scheme_faqs("6a02fb5ef93a81a34ce51eaf")

        self.assertTrue(result["available"])
        self.assertEqual(result["faq_count"], 1)
        faq = result["faqs"][0]
        self.assertEqual(faq["question"], "What is required?")
        self.assertEqual(faq["answer_markdown"], "Answer text")
        self.assertEqual(
            faq["answer_structured"],
            [{"children": [{"text": "Answer text"}]}],
        )

    def test_empty_faq_list_is_available(self):
        service = make_service()
        payload = {
            "status": "Success",
            "statusCode": 200,
            "data": {
                "schemeId": "6a02fb5ef93a81a34ce51eaf",
                "en": {"faqs": []},
            },
        }
        with patch.object(service, "_http_get_json", return_value=(200, payload)):
            result = service.get_scheme_faqs("6a02fb5ef93a81a34ce51eaf")
        self.assertTrue(result["available"])
        self.assertEqual(result["faq_count"], 0)
        self.assertEqual(result["faqs"], [])

    def test_missing_faqs_key_is_unavailable(self):
        service = make_service()
        payload = {
            "status": "Success",
            "statusCode": 200,
            "data": {"schemeId": "6a02fb5ef93a81a34ce51eaf", "en": {}},
        }
        with patch.object(service, "_http_get_json", return_value=(200, payload)):
            result = service.get_scheme_faqs("6a02fb5ef93a81a34ce51eaf")
        self.assertFalse(result["available"])
        self.assertIn("not evidence", result["note"].lower())


class NewsTests(unittest.TestCase):
    def test_missing_api_key_returns_unavailable_without_calling_api(self):
        service = make_service(api_key=None)
        with patch.object(service, "_http_get_json") as mock_get:
            result = service.get_scheme_news("6a02fb5ef93a81a34ce51eaf")
        mock_get.assert_not_called()
        self.assertFalse(result["available"])
        self.assertIn("MYSCHEME_API_KEY", result["reason"])
        self.assertEqual(
            result["source"]["endpoint"],
            "https://api.myscheme.gov.in/schemes/v6/public/schemes/"
            "6a02fb5ef93a81a34ce51eaf/news?lang=en",
        )

    def test_uses_server_side_header_and_normalizes_news(self):
        service = make_service(api_key="test-secret")
        payload = {
            "status": "Success",
            "statusCode": 200,
            "data": {
                "news": [
                    {
                        "title": "Deadline extended",
                        "description": "New last date<br>is 31 March",
                        "url": "/schemes/pm-vikas",
                        "publishedAt": "2026-12-20",
                        "sourceName": "MyScheme",
                    },
                    {"foo": "bar"},
                ]
            },
        }
        with patch.object(
            service, "_http_get_json", return_value=(200, payload)
        ) as mock_get:
            result = service.get_scheme_news("6a02fb5ef93a81a34ce51eaf")

        endpoint = (
            "https://api.myscheme.gov.in/schemes/v6/public/schemes/"
            "6a02fb5ef93a81a34ce51eaf/news?lang=en"
        )
        mock_get.assert_called_once_with(endpoint, headers={"X-Api-Key": "test-secret"})
        self.assertTrue(result["available"])
        self.assertEqual(result["news_count"], 2)
        first = result["news"][0]
        self.assertEqual(first["title"], "Deadline extended")
        self.assertEqual(first["summary"], "New last date\nis 31 March")
        self.assertEqual(
            first["url"], "https://www.myscheme.gov.in/schemes/pm-vikas"
        )
        self.assertEqual(first["published_at"], "2026-12-20")
        self.assertEqual(first["source_name"], "MyScheme")
        self.assertEqual(result["news"][1], {"raw": {"foo": "bar"}})
        self.assertNotIn("test-secret", json.dumps(result))

    def test_forbidden_is_unavailable_and_mentions_key(self):
        service = make_service(api_key="secret-value")
        with patch.object(
            service, "_http_get_json", return_value=(403, {"message": "Forbidden"})
        ):
            result = service.get_scheme_news("6a02fb5ef93a81a34ce51eaf")
        self.assertFalse(result["available"])
        self.assertIn("HTTP 403", result["reason"])
        self.assertIn("MYSCHEME_API_KEY", result["reason"])
        self.assertIn("not evidence", result["note"].lower())
        self.assertNotIn("secret-value", json.dumps(result))

    def test_accepts_direct_list_news_payload(self):
        service = make_service(api_key="secret-value")
        with patch.object(
            service,
            "_http_get_json",
            return_value=(200, [{"headline": "Update", "link": "https://example.gov.in"}]),
        ):
            result = service.get_scheme_news("6a02fb5ef93a81a34ce51eaf")
        self.assertTrue(result["available"])
        self.assertEqual(result["news"][0]["title"], "Update")
        self.assertEqual(result["news"][0]["url"], "https://example.gov.in")


if __name__ == "__main__":
    unittest.main()
