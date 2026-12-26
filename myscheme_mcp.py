"""MyScheme MCP server for Scheme Saathi's Discovery Agent.

Exposes read-only MyScheme API tools over MCP:
- myscheme_search_schemes
- myscheme_get_scheme_details
- myscheme_get_scheme_documents
- myscheme_get_scheme_faqs
- myscheme_get_scheme_news

Run over stdio (default; launched by main.py):
    python myscheme_mcp.py

Or run as a streamable HTTP server:
    python myscheme_mcp.py --transport streamable-http --host 127.0.0.1 --port 8765

Environment:
    MYSCHEME_API_KEY          Server-side API key used only for the news endpoint.
    MYSCHEME_WEB_BASE_URL     Defaults to https://www.myscheme.gov.in
    MYSCHEME_NEWS_BASE_URL    Defaults to https://api.myscheme.gov.in
    MYSCHEME_TIMEOUT_SECONDS  Per-request timeout (default 30).
"""

import argparse
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import html
import json
import logging
import os
import re
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations


log = logging.getLogger("scheme_saathi.myscheme")

WEB_BASE_URL = "https://www.myscheme.gov.in"
NEWS_BASE_URL = "https://api.myscheme.gov.in"
DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_SEARCH_LIMIT = 25
DEFAULT_SEARCH_LIMIT = 8

_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
_SCHEME_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
_LANG_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{2,8})?$")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")

_UNAVAILABLE_NOTES = {
    "documents": (
        "The documents list could not be retrieved. This is not evidence that "
        "the scheme has no required documents."
    ),
    "faqs": (
        "FAQs could not be retrieved. This is not evidence that the scheme has "
        "no FAQs."
    ),
    "news": (
        "News could not be retrieved. This is not evidence that the scheme has "
        "no news."
    ),
}

READ_ONLY_TOOL = ToolAnnotations(read_only_hint=True, open_world_hint=True)


class MySchemeError(RuntimeError):
    """Raised when MyScheme data cannot be fetched or validated."""


@dataclass(frozen=True)
class MySchemeConfig:
    api_key: str | None = None
    web_base_url: str = WEB_BASE_URL
    news_base_url: str = NEWS_BASE_URL
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS

    @classmethod
    def from_env(cls) -> "MySchemeConfig":
        timeout_raw = (os.getenv("MYSCHEME_TIMEOUT_SECONDS") or "").strip()
        try:
            timeout = float(timeout_raw) if timeout_raw else DEFAULT_TIMEOUT_SECONDS
        except ValueError:
            timeout = DEFAULT_TIMEOUT_SECONDS
        return cls(
            api_key=(os.getenv("MYSCHEME_API_KEY") or "").strip() or None,
            web_base_url=(
                os.getenv("MYSCHEME_WEB_BASE_URL") or WEB_BASE_URL
            ).rstrip("/"),
            news_base_url=(
                os.getenv("MYSCHEME_NEWS_BASE_URL") or NEWS_BASE_URL
            ).rstrip("/"),
            timeout_seconds=max(1.0, timeout),
        )


# ---------------------------------------------------------------------------
# Normalization helpers
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _compact(values: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in values.items()
        if value is not None and value != "" and value != [] and value != {}
    }


def _as_text(value: Any) -> str | None:
    if isinstance(value, str):
        value = value.strip()
        return value or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _labels(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, dict):
        label = value.get("label")
        if label is None:
            label = value.get("name")
        if label is None:
            label = value.get("value")
        text = _as_text(label)
        return [text] if text else []
    if isinstance(value, list):
        labels: list[str] = []
        for item in value:
            labels.extend(_labels(item))
        return labels
    text = _as_text(value)
    return [text] if text else []


def _first_label(value: Any) -> str | None:
    labels = _labels(value)
    return labels[0] if labels else None


def _clean_markdown(value: Any) -> str:
    """Convert MyScheme markdown-like text into clean plain text.

    Replaces ``<br>`` fragments with newlines, removes other HTML tags and
    unescapes entities so fragments are safe to show or pass to the model.
    """
    if not isinstance(value, str) or not value.strip():
        return ""
    text = html.unescape(value).replace("\xa0", " ")
    text = _BR_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines).strip())


def _structured_text(value: Any) -> str:
    """Extract readable text from MyScheme structured content blocks."""
    chunks: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            text = node.get("text")
            if isinstance(text, str) and text.strip():
                chunks.append(text.strip())
            for key in ("children", "items", "listItems", "content"):
                children = node.get(key)
                if isinstance(children, list):
                    for child in children:
                        walk(child)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, str) and node.strip():
            chunks.append(node.strip())

    walk(value)
    return "\n".join(chunks)


def _validate_lang(lang: str) -> str:
    value = (lang or "en").strip() or "en"
    if not _LANG_RE.match(value):
        raise ValueError("lang must be a short language code such as 'en'")
    return value


def _validate_slug(slug: str) -> str:
    value = (slug or "").strip()
    if not _SLUG_RE.match(value):
        raise ValueError(
            "slug must be a scheme slug such as 'pm-vikas' from "
            "myscheme_search_schemes"
        )
    return value


def _validate_scheme_id(scheme_id: str) -> str:
    value = (scheme_id or "").strip()
    if not _SCHEME_ID_RE.match(value):
        raise ValueError(
            "scheme_id must be the ID returned by myscheme_get_scheme_details"
        )
    return value


def _extract_error_message(payload: Any) -> str:
    parts: list[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str):
            text = value.strip()
            if text and text not in ("{}", "null", "[]") and text not in parts:
                parts.append(text)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    add(item.get("message") or item.get("error") or item.get("detail"))
                else:
                    add(item)
        elif isinstance(value, dict):
            add(value.get("message") or value.get("error") or value.get("detail"))

    if isinstance(payload, dict):
        add(payload.get("errorDescription"))
        error = payload.get("error")
        if isinstance(error, str):
            text = error.strip()
            if text and text not in ("{}", "null", "[]"):
                try:
                    error = json.loads(text)
                except json.JSONDecodeError:
                    pass
        add(error)
        add(payload.get("message"))
        add(payload.get("detail"))
    elif isinstance(payload, list):
        add(payload)
    return ": ".join(parts[:3])


def _validate_apisetu_payload(http_status: int, payload: Any) -> dict[str, Any]:
    """Validate the captured apisetu wrapper and return its data object."""
    if not isinstance(payload, dict):
        raise MySchemeError(
            f"MyScheme request failed: unexpected response format (HTTP {http_status})"
        )
    status_text = payload.get("status")
    status_code = payload.get("statusCode")
    if (
        http_status != 200
        or status_code != 200
        or str(status_text).lower() != "success"
    ):
        detail = _extract_error_message(payload) or "unknown error"
        raise MySchemeError(
            "MyScheme request failed "
            f"(status={status_text!r}, statusCode={status_code!r}): {detail}"
        )
    data = payload.get("data")
    if not isinstance(data, dict) or not data:
        raise MySchemeError("MyScheme response did not include a data object")
    return data


def _validate_news_payload(http_status: int, payload: Any) -> Any:
    """Validate the news endpoint, which may not share the apisetu wrapper."""
    if http_status != 200:
        message = f"MyScheme news API returned HTTP {http_status}"
        detail = _extract_error_message(payload)
        if detail:
            message += f": {detail}"
        if http_status in (401, 403):
            message += ". Verify the server-side MYSCHEME_API_KEY."
        raise MySchemeError(message)
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        raise MySchemeError("MyScheme news API returned an unexpected response")

    status_code = payload.get("statusCode")
    status_text = payload.get("status")
    if status_code is not None and str(status_code) != "200":
        detail = _extract_error_message(payload) or f"statusCode={status_code!r}"
        raise MySchemeError(f"MyScheme news API reported failure: {detail}")
    if status_text is not None and str(status_text).lower() != "success":
        detail = _extract_error_message(payload) or f"status={status_text!r}"
        raise MySchemeError(f"MyScheme news API reported failure: {detail}")

    if "data" in payload:
        if payload["data"] is None:
            raise MySchemeError("MyScheme news response did not include data")
        return payload["data"]
    for key in ("news", "items", "articles", "results"):
        if isinstance(payload.get(key), list):
            return payload
    if any(key in payload for key in ("title", "newsTitle", "headline", "heading")):
        return [payload]
    raise MySchemeError("MyScheme news response did not include data")


def _normalize_search_item(
    item: dict[str, Any], web_base_url: str
) -> dict[str, Any] | None:
    fields = item.get("fields")
    if not isinstance(fields, dict):
        return None
    slug = _as_text(fields.get("slug") or item.get("slug"))
    if not slug:
        log.warning("Skipping MyScheme search hit without a slug")
        return None
    return _compact(
        {
            "slug": slug,
            "scheme_name": _as_text(fields.get("schemeName")),
            "scheme_short_title": _as_text(fields.get("schemeShortTitle")),
            "brief_description": _clean_markdown(fields.get("briefDescription")),
            "level": _first_label(fields.get("level")),
            "scheme_for": _first_label(fields.get("schemeFor")),
            "categories": _labels(fields.get("schemeCategory")),
            "beneficiary_states": _labels(fields.get("beneficiaryState")),
            "ministry": _first_label(fields.get("nodalMinistryName")),
            "department": _first_label(fields.get("nodalDepartmentName")),
            "target_beneficiaries": _labels(fields.get("targetBeneficiaries")),
            "tags": _labels(fields.get("tags")),
            "open_date": fields.get("schemeOpenDate"),
            "close_date": fields.get("schemeCloseDate"),
            "page_url": f"{web_base_url}/schemes/{slug}",
        }
    )


def _normalize_news_item(
    item: dict[str, Any], web_base_url: str
) -> dict[str, Any]:
    def pick(*keys: str) -> Any:
        for key in keys:
            value = item.get(key)
            if value is not None and value != "":
                return value
        return None

    title = _as_text(
        pick("title", "newsTitle", "headline", "heading", "subject", "name")
    )
    summary_raw = pick(
        "description",
        "summary",
        "newsDescription",
        "shortDescription",
        "content",
        "details",
        "body",
    )
    summary = _clean_markdown(summary_raw) if isinstance(summary_raw, str) else ""
    url = _as_text(
        pick("url", "link", "newsUrl", "sourceUrl", "redirectUrl", "href")
    )
    if url and url.startswith("/"):
        url = f"{web_base_url}{url}"

    source_name = pick("sourceName", "source", "publisher")
    if isinstance(source_name, dict):
        source_name = (
            source_name.get("label")
            or source_name.get("name")
            or source_name.get("title")
        )
    published_at = pick(
        "publishedAt",
        "publishedDate",
        "publishDate",
        "newsDate",
        "date",
        "createdAt",
        "updatedAt",
    )
    if isinstance(published_at, (int, float)) and not isinstance(
        published_at, bool
    ):
        published_at = str(published_at)
    elif not isinstance(published_at, str) or not published_at.strip():
        published_at = None

    entry = _compact(
        {
            "id": _as_text(pick("id", "newsId", "news_id", "_id")),
            "title": title,
            "summary": summary,
            "url": url,
            "published_at": published_at,
            "source_name": _as_text(source_name),
        }
    )
    if not (entry.get("title") or entry.get("summary") or entry.get("url")):
        entry["raw"] = item
    return entry


def _normalize_news_payload(
    data: Any, web_base_url: str
) -> list[dict[str, Any]]:
    items: Any = None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("news", "items", "articles", "results", "records", "updates"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
        if items is None:
            locale = data.get("en")
            if isinstance(locale, dict):
                for key in ("news", "items", "articles", "results", "records"):
                    if isinstance(locale.get(key), list):
                        items = locale[key]
                        break
        if items is None:
            if any(
                key in data
                for key in ("title", "newsTitle", "headline", "heading")
            ):
                items = [data]
            else:
                raise MySchemeError(
                    "News response did not contain a recognizable list of news items"
                )
    else:
        raise MySchemeError("News response had an unexpected format")

    normalized: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, dict):
            normalized.append(_normalize_news_item(item, web_base_url))
        elif isinstance(item, str) and item.strip():
            normalized.append({"title": _clean_markdown(item)})
    return normalized


# ---------------------------------------------------------------------------
# MyScheme service
# ---------------------------------------------------------------------------


class MySchemeService:
    """Thin validated client for the observed MyScheme endpoints."""

    def __init__(self, config: MySchemeConfig | None = None):
        self.config = config or MySchemeConfig.from_env()

    # -- URLs ---------------------------------------------------------------

    def search_url(self, keyword: str, start: int, limit: int, lang: str) -> str:
        query = urlencode(
            {
                "lang": lang,
                "q": "[]",
                "keyword": keyword,
                "sort": "",
                "from": start,
                "size": limit,
            }
        )
        return f"{self.config.web_base_url}/api/apisetu/search/schemes?{query}"

    def details_url(self, slug: str, lang: str) -> str:
        query = urlencode({"slug": slug, "lang": lang})
        return f"{self.config.web_base_url}/api/apisetu/schemes?{query}"

    def documents_url(self, scheme_id: str, lang: str) -> str:
        path_id = quote(scheme_id, safe="")
        query = urlencode({"lang": lang})
        return (
            f"{self.config.web_base_url}/api/apisetu/schemes/"
            f"{path_id}/documents?{query}"
        )

    def faqs_url(self, scheme_id: str, lang: str) -> str:
        path_id = quote(scheme_id, safe="")
        query = urlencode({"lang": lang})
        return (
            f"{self.config.web_base_url}/api/apisetu/schemes/"
            f"{path_id}/faqs?{query}"
        )

    def news_url(self, scheme_id: str, lang: str) -> str:
        path_id = quote(scheme_id, safe="")
        query = urlencode({"lang": lang})
        return (
            f"{self.config.news_base_url}/schemes/v6/public/schemes/"
            f"{path_id}/news?{query}"
        )

    # -- HTTP / source metadata --------------------------------------------

    def _http_get_json(
        self, url: str, headers: dict[str, str] | None = None
    ) -> tuple[int, Any]:
        request = Request(
            url,
            headers={
                "Accept": "application/json",
                "User-Agent": "SchemeSaathi-MySchemeMCP/1.0",
                **(headers or {}),
            },
        )
        try:
            with urlopen(request, timeout=self.config.timeout_seconds) as response:
                raw = response.read()
                http_status = response.status
        except HTTPError as exc:
            raw = exc.read()
            http_status = exc.code
        except (URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise MySchemeError(f"MyScheme request failed: {reason}") from exc

        try:
            payload = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise MySchemeError(
                f"MyScheme returned non-JSON content (HTTP {http_status})"
            ) from exc
        return http_status, payload

    def _source(
        self,
        endpoint: str,
        *,
        scheme_id: str | None = None,
        slug: str | None = None,
    ) -> dict[str, Any]:
        return _compact(
            {
                "provider": "MyScheme",
                "authority": "primary",
                "endpoint": endpoint,
                "retrieved_at": _utc_now(),
                "scheme_id": scheme_id,
                "slug": slug,
                "page_url": (
                    f"{self.config.web_base_url}/schemes/{slug}" if slug else None
                ),
            }
        )

    def _unavailable(
        self, resource: str, scheme_id: str, endpoint: str, reason: str
    ) -> dict[str, Any]:
        return {
            "available": False,
            "scheme_id": scheme_id,
            "reason": reason,
            "note": _UNAVAILABLE_NOTES[resource],
            "source": self._source(endpoint, scheme_id=scheme_id),
        }

    # -- Tools --------------------------------------------------------------

    def search_schemes(
        self,
        keyword: str = "",
        limit: int = DEFAULT_SEARCH_LIMIT,
        start: int = 0,
        lang: str = "en",
    ) -> dict[str, Any]:
        keyword = (keyword or "").strip()
        lang = _validate_lang(lang)
        try:
            limit_value = max(1, min(int(limit), MAX_SEARCH_LIMIT))
            start_value = max(0, int(start))
        except (TypeError, ValueError) as exc:
            raise ValueError("limit and start must be integers") from exc

        endpoint = self.search_url(keyword, start_value, limit_value, lang)
        http_status, payload = self._http_get_json(endpoint)
        data = _validate_apisetu_payload(http_status, payload)

        hits = data.get("hits")
        if not isinstance(hits, dict):
            raise MySchemeError("Search response did not include 'hits'")
        raw_items = hits.get("items")
        if not isinstance(raw_items, list):
            raise MySchemeError("Search response did not include a 'hits.items' list")

        page = hits.get("page") if isinstance(hits.get("page"), dict) else {}
        summary = (
            data.get("summary") if isinstance(data.get("summary"), dict) else {}
        )
        results = [
            normalized
            for item in raw_items
            if isinstance(item, dict)
            and (normalized := _normalize_search_item(item, self.config.web_base_url))
        ]
        return {
            "query": {
                "keyword": keyword,
                "lang": lang,
                "start": start_value,
                "limit": limit_value,
            },
            "pagination": _compact(
                {
                    "total": summary.get("total", page.get("total")),
                    "from": page.get("from", start_value),
                    "size": page.get("size", limit_value),
                    "returned": len(results),
                    "total_pages": page.get("totalPages"),
                }
            ),
            "results": results,
            "source": self._source(endpoint),
        }

    def get_scheme_details(self, slug: str, lang: str = "en") -> dict[str, Any]:
        slug = _validate_slug(slug)
        lang = _validate_lang(lang)
        endpoint = self.details_url(slug, lang)
        http_status, payload = self._http_get_json(endpoint)
        data = _validate_apisetu_payload(http_status, payload)

        scheme_id = _as_text(data.get("_id"))
        if not scheme_id:
            raise MySchemeError("Scheme details response did not include '_id'")
        returned_slug = _as_text(data.get("slug")) or slug
        locale = data.get("en")
        if not isinstance(locale, dict) or not locale:
            raise MySchemeError(
                "Scheme details response did not include 'en' content"
            )

        basic = (
            locale.get("basicDetails")
            if isinstance(locale.get("basicDetails"), dict)
            else {}
        )
        content = (
            locale.get("schemeContent")
            if isinstance(locale.get("schemeContent"), dict)
            else {}
        )
        criteria = (
            locale.get("eligibilityCriteria")
            if isinstance(locale.get("eligibilityCriteria"), dict)
            else {}
        )
        page_url = f"{self.config.web_base_url}/schemes/{returned_slug}"

        benefits_md = _clean_markdown(content.get("benefits_md"))
        benefits_structured = content.get("benefits")
        if not benefits_md and benefits_structured:
            benefits_md = _clean_markdown(_structured_text(benefits_structured))

        eligibility_md = _clean_markdown(criteria.get("eligibilityDescription_md"))
        eligibility_structured = criteria.get("eligibilityDescription")
        if not eligibility_md and eligibility_structured:
            eligibility_md = _clean_markdown(
                _structured_text(eligibility_structured)
            )

        exclusions_md = _clean_markdown(content.get("exclusions_md"))
        exclusions_structured = content.get("exclusions")
        if not exclusions_md and exclusions_structured:
            exclusions_md = _clean_markdown(_structured_text(exclusions_structured))

        application_process: list[dict[str, Any]] = []
        raw_process = locale.get("applicationProcess")
        if isinstance(raw_process, list):
            for entry in raw_process:
                if not isinstance(entry, dict):
                    continue
                process_structured = entry.get("process")
                process_md = _clean_markdown(entry.get("process_md"))
                if not process_md and process_structured:
                    process_md = _clean_markdown(
                        _structured_text(process_structured)
                    )
                step = _compact(
                    {
                        "mode": _first_label(entry.get("mode")) or "Unspecified",
                        "markdown": process_md,
                        "structured": process_structured,
                    }
                )
                if step:
                    application_process.append(step)

        details = _compact(
            {
                "scheme_id": scheme_id,
                "slug": returned_slug,
                "page_url": page_url,
                "scheme_name": _as_text(basic.get("schemeName")),
                "scheme_short_title": _as_text(basic.get("schemeShortTitle")),
                "level": _first_label(basic.get("level")),
                "scheme_type": _first_label(basic.get("schemeType")),
                "scheme_for": _first_label(basic.get("schemeFor")),
                "categories": _labels(basic.get("schemeCategory")),
                "sub_categories": _labels(basic.get("schemeSubCategory")),
                "ministry": _first_label(basic.get("nodalMinistryName")),
                "department": _first_label(basic.get("nodalDepartmentName")),
                "target_beneficiaries": _labels(basic.get("targetBeneficiaries")),
                "tags": _labels(basic.get("tags")),
                "dbt_scheme": basic.get("dbtScheme"),
                "open_date": basic.get("schemeOpenDate"),
                "close_date": basic.get("schemeCloseDate"),
                "brief_description": _clean_markdown(content.get("briefDescription")),
                "detailed_description": _compact(
                    {
                        "markdown": _clean_markdown(
                            content.get("detailedDescription_md")
                        ),
                        "structured": content.get("detailedDescription"),
                    }
                ),
                "benefits": _compact(
                    {
                        "types": _first_label(content.get("benefitTypes")),
                        "markdown": benefits_md,
                        "structured": benefits_structured,
                    }
                ),
                "eligibility": _compact(
                    {
                        "markdown": eligibility_md,
                        "structured": eligibility_structured,
                    }
                ),
                "exclusions": _compact(
                    {
                        "markdown": exclusions_md,
                        "structured": exclusions_structured,
                    }
                ),
                "application_process": application_process,
                "references": (
                    content.get("references")
                    if isinstance(content.get("references"), list)
                    else []
                ),
                "scheme_definitions": (
                    locale.get("schemeDefinitions")
                    if isinstance(locale.get("schemeDefinitions"), list)
                    else []
                ),
                "scheme_image_url": _as_text(content.get("schemeImageUrl")),
            }
        )
        details["source"] = self._source(
            endpoint, scheme_id=scheme_id, slug=returned_slug
        )
        return details

    def get_scheme_documents(
        self, scheme_id: str, lang: str = "en"
    ) -> dict[str, Any]:
        scheme_id = _validate_scheme_id(scheme_id)
        lang = _validate_lang(lang)
        endpoint = self.documents_url(scheme_id, lang)
        try:
            http_status, payload = self._http_get_json(endpoint)
            data = _validate_apisetu_payload(http_status, payload)
            locale = data.get("en")
            if not isinstance(locale, dict) or not locale:
                raise MySchemeError(
                    "Documents response did not include 'en' content"
                )
            raw_md = locale.get("documentsRequired_md")
            structured = locale.get("documents_required")
            if raw_md is None and structured is None:
                raise MySchemeError(
                    "Documents response did not include the expected document fields"
                )
            markdown = _clean_markdown(raw_md) if raw_md is not None else ""
            if not markdown and structured:
                markdown = _clean_markdown(_structured_text(structured))
            resolved_id = _as_text(data.get("schemeId")) or scheme_id
            return {
                "available": True,
                "scheme_id": resolved_id,
                "documents_markdown": markdown,
                "documents_structured": (
                    structured if structured is not None else []
                ),
                "source": self._source(endpoint, scheme_id=resolved_id),
            }
        except MySchemeError as exc:
            log.warning("MyScheme documents unavailable for %s: %s", scheme_id, exc)
            return self._unavailable("documents", scheme_id, endpoint, str(exc))

    def get_scheme_faqs(self, scheme_id: str, lang: str = "en") -> dict[str, Any]:
        scheme_id = _validate_scheme_id(scheme_id)
        lang = _validate_lang(lang)
        endpoint = self.faqs_url(scheme_id, lang)
        try:
            http_status, payload = self._http_get_json(endpoint)
            data = _validate_apisetu_payload(http_status, payload)
            locale = data.get("en")
            if not isinstance(locale, dict) or not locale:
                raise MySchemeError("FAQs response did not include 'en' content")
            raw_faqs = locale.get("faqs")
            if not isinstance(raw_faqs, list):
                raise MySchemeError("FAQs response did not include a 'faqs' list")

            faqs: list[dict[str, Any]] = []
            for item in raw_faqs:
                if not isinstance(item, dict):
                    continue
                question = _clean_markdown(item.get("question"))
                structured_answer = item.get("answer")
                answer_md = _clean_markdown(item.get("answer_md"))
                if not answer_md and structured_answer:
                    answer_md = _clean_markdown(_structured_text(structured_answer))
                faq = _compact(
                    {
                        "question": question,
                        "answer_markdown": answer_md,
                        "answer_structured": structured_answer,
                    }
                )
                if faq:
                    faqs.append(faq)
            resolved_id = _as_text(data.get("schemeId")) or scheme_id
            return {
                "available": True,
                "scheme_id": resolved_id,
                "faq_count": len(faqs),
                "faqs": faqs,
                "source": self._source(endpoint, scheme_id=resolved_id),
            }
        except MySchemeError as exc:
            log.warning("MyScheme FAQs unavailable for %s: %s", scheme_id, exc)
            return self._unavailable("faqs", scheme_id, endpoint, str(exc))

    def get_scheme_news(self, scheme_id: str, lang: str = "en") -> dict[str, Any]:
        scheme_id = _validate_scheme_id(scheme_id)
        lang = _validate_lang(lang)
        endpoint = self.news_url(scheme_id, lang)
        if not self.config.api_key:
            return self._unavailable(
                "news",
                scheme_id,
                endpoint,
                "MYSCHEME_API_KEY is not configured on the server, so the "
                "MyScheme news endpoint cannot be called.",
            )
        try:
            http_status, payload = self._http_get_json(
                endpoint, headers={"X-Api-Key": self.config.api_key}
            )
            data = _validate_news_payload(http_status, payload)
            news = _normalize_news_payload(data, self.config.web_base_url)
            return {
                "available": True,
                "scheme_id": scheme_id,
                "news_count": len(news),
                "news": news,
                "source": self._source(endpoint, scheme_id=scheme_id),
            }
        except MySchemeError as exc:
            log.warning("MyScheme news unavailable for %s: %s", scheme_id, exc)
            return self._unavailable("news", scheme_id, endpoint, str(exc))


# ---------------------------------------------------------------------------
# MCP server
# ---------------------------------------------------------------------------

SERVER_INSTRUCTIONS = """\
This server is Scheme Saathi's primary source of truth for Indian government \
scheme information. Use it before external web search for scheme discovery, \
eligibility, benefits, required documents, FAQs, news and application steps.

Workflow:
1. Call myscheme_search_schemes to find candidates and obtain their slugs.
2. Call myscheme_get_scheme_details for each relevant slug to verify details and \
obtain the scheme_id.
3. Use that scheme_id with myscheme_get_scheme_documents, myscheme_get_scheme_faqs \
and myscheme_get_scheme_news when those resources are needed.

If a related-resource tool returns available=false, treat the resource as \
unavailable from MyScheme: do not claim the scheme has no documents, FAQs or news. \
Preserve source metadata (endpoint, retrieved_at, scheme_id) in your findings.\
"""


def create_server(service: MySchemeService | None = None) -> MCPServer:
    """Build the MyScheme MCP server with all five read-only tools."""
    service = service or MySchemeService()
    server = MCPServer(
        name="scheme-saathi-myscheme",
        title="Scheme Saathi - MyScheme MCP",
        description=(
            "Primary MyScheme data source for Scheme Saathi's Discovery Agent"
        ),
        instructions=SERVER_INSTRUCTIONS,
        version="1.0.0",
    )

    @server.tool(
        name="myscheme_search_schemes",
        description=(
            "Search the official MyScheme database (primary source). Use this "
            "FIRST for government scheme discovery, scholarship, benefit, "
            "eligibility or application questions. Returns matching schemes "
            "with slug, summary, level, categories, states and a MyScheme page "
            "URL. Prefer short keywords and try broader or alternate keywords "
            "when results are thin. Next, call myscheme_get_scheme_details for "
            "relevant slugs. keyword may be empty to browse the default list; "
            "paginate with start and limit (max 25)."
        ),
        annotations=READ_ONLY_TOOL,
        structured_output=False,
    )
    async def myscheme_search_schemes(
        keyword: str = "",
        limit: int = DEFAULT_SEARCH_LIMIT,
        start: int = 0,
        lang: str = "en",
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                service.search_schemes, keyword, limit, start, lang
            )
        except (MySchemeError, ValueError) as exc:
            raise ToolError(f"MyScheme search failed: {exc}") from exc

    @server.tool(
        name="myscheme_get_scheme_details",
        description=(
            "Fetch full official MyScheme details for one scheme by its slug "
            "(from myscheme_search_schemes). Returns scheme_id, descriptions, "
            "eligibility, benefits, exclusions, application process, references "
            "and source metadata. Read details before recommending a scheme. "
            "Use the returned scheme_id with the documents, FAQs and news tools."
        ),
        annotations=READ_ONLY_TOOL,
        structured_output=False,
    )
    async def myscheme_get_scheme_details(
        slug: str, lang: str = "en"
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(service.get_scheme_details, slug, lang)
        except (MySchemeError, ValueError) as exc:
            raise ToolError(f"MyScheme scheme details failed: {exc}") from exc

    @server.tool(
        name="myscheme_get_scheme_documents",
        description=(
            "Fetch the official required-documents list for a scheme by its "
            "scheme_id (from myscheme_get_scheme_details). Returns available=true "
            "with documents_markdown and structured documents, or available=false "
            "with a reason. Treat available=false as unavailable from MyScheme, "
            "NOT as proof that no documents are required."
        ),
        annotations=READ_ONLY_TOOL,
        structured_output=False,
    )
    async def myscheme_get_scheme_documents(
        scheme_id: str, lang: str = "en"
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                service.get_scheme_documents, scheme_id, lang
            )
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(
        name="myscheme_get_scheme_faqs",
        description=(
            "Fetch official MyScheme FAQs for a scheme by its scheme_id (from "
            "myscheme_get_scheme_details). Returns available=true with question "
            "and answer fields, or available=false with a reason. Treat "
            "available=false as unavailable from MyScheme, NOT as proof that the "
            "scheme has no FAQs."
        ),
        annotations=READ_ONLY_TOOL,
        structured_output=False,
    )
    async def myscheme_get_scheme_faqs(
        scheme_id: str, lang: str = "en"
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(service.get_scheme_faqs, scheme_id, lang)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(
        name="myscheme_get_scheme_news",
        description=(
            "Fetch official MyScheme news updates for a scheme by its scheme_id "
            "(from myscheme_get_scheme_details). Requires a server-side "
            "MYSCHEME_API_KEY. When the key is missing or the endpoint fails, "
            "returns available=false with a reason. Treat available=false as "
            "unavailable, NOT as proof that the scheme has no news."
        ),
        annotations=READ_ONLY_TOOL,
        structured_output=False,
    )
    async def myscheme_get_scheme_news(
        scheme_id: str, lang: str = "en"
    ) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(service.get_scheme_news, scheme_id, lang)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

    return server


def main(argv: list[str] | None = None) -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Scheme Saathi MyScheme MCP server")
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default=os.getenv("MYSCHEME_MCP_TRANSPORT", "stdio"),
    )
    parser.add_argument(
        "--host", default=os.getenv("MYSCHEME_MCP_HOST", "127.0.0.1")
    )
    parser.add_argument(
        "--port", type=int, default=int(os.getenv("MYSCHEME_MCP_PORT", "8765"))
    )
    parser.add_argument("--path", default="/mcp")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=os.getenv("MYSCHEME_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )
    server = create_server(MySchemeService(MySchemeConfig.from_env()))
    if args.transport == "stdio":
        server.run(transport="stdio")
    else:
        server.run(
            transport="streamable-http",
            host=args.host,
            port=args.port,
            streamable_http_path=args.path,
        )


if __name__ == "__main__":
    main()
