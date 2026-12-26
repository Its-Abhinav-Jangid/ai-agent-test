"""Structured JSON schema for Scheme Saathi's final answers.

The synthesizer returns a ``DiscoveryAnswer``. Every scheme card always carries
the same set of fields (empty string / empty list when there is no evidence),
so the API and web UI can render answers consistently and never mistake a
missing retrieval for "none".
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, Field, ValidationError


DEFAULT_DISCLAIMER = (
    "This guidance is based on official MyScheme information retrieved at the "
    "timestamps shown and is for general awareness only. Final eligibility and "
    "benefits are decided by the implementing department."
)


class StructuredAnswerError(ValueError):
    """Raised when the synthesizer output is not valid structured JSON."""


class SourceRef(BaseModel):
    label: str = Field(
        description=(
            "Short human-readable label, e.g. 'MyScheme scheme details', "
            "'MyScheme required documents', 'National Scholarship Portal'."
        )
    )
    url: str = Field(
        description="Page URL for the source. Use an empty string when none exists."
    )
    endpoint: str = Field(
        description=(
            "MCP/API endpoint or tool that supplied the fact, including the "
            "query string when known. Use an empty string for non-API web "
            "sources."
        )
    )
    retrieved_at: str = Field(
        description=(
            "UTC ISO-8601 retrieval timestamp from tool metadata. Use an empty "
            "string when the source has no retrieval timestamp."
        )
    )


class FAQItem(BaseModel):
    question: str = Field(description="FAQ question from MyScheme.")
    answer: str = Field(description="FAQ answer as plain text.")


class NewsItem(BaseModel):
    title: str = Field(description="News headline.")
    summary: str = Field(
        description="Brief plain-text summary; use an empty string if none."
    )
    published_at: str = Field(
        description=(
            "Publication date or timestamp as reported; use an empty string "
            "if unknown."
        )
    )
    url: str = Field(
        description="News link; use an empty string if none."
    )


class SchemeCard(BaseModel):
    """Consistent per-scheme fields. Every field is present on every scheme."""

    name: str = Field(description="Official scheme name.")
    short_title: str = Field(
        description="Short title or acronym; empty string if none."
    )
    scheme_id: str = Field(
        description="MyScheme scheme ID from the details tool; empty string if unknown."
    )
    slug: str = Field(description="MyScheme slug; empty string if unknown.")
    level: str = Field(
        description="Government level, e.g. Central or State; empty string if unknown."
    )
    scheme_for: str = Field(
        description=(
            "Target beneficiary type, e.g. Individual; empty string if unknown."
        )
    )
    categories: list[str] = Field(
        description="Scheme categories as listed on MyScheme; empty list if none."
    )
    myscheme_url: str = Field(
        description="Official MyScheme page URL; empty string if unknown."
    )
    why_it_may_fit: str = Field(
        description=(
            "Short plain-language explanation tying the scheme to the citizen's "
            "stated circumstances, noting any assumptions."
        )
    )
    benefits: list[str] = Field(
        description="Key benefits from MyScheme; empty list if none retrieved."
    )
    eligibility: list[str] = Field(
        description="Eligibility conditions from MyScheme; empty list if none retrieved."
    )
    missing_information: list[str] = Field(
        description=(
            "Citizen facts still needed to confirm eligibility; empty list if none."
        )
    )
    required_documents: list[str] = Field(
        description=(
            "Required documents from the documents tool; empty list if none retrieved."
        )
    )
    documents_note: str = Field(
        description=(
            "Empty string when documents were retrieved (even if the list is "
            "empty). Otherwise briefly say they were unavailable, failed, or "
            "not checked for this request."
        )
    )
    application_mode: str = Field(
        description="Application mode, e.g. Online or Offline; empty string if unknown."
    )
    application_steps: list[str] = Field(
        description="Application steps in order; empty list if none retrieved."
    )
    faqs: list[FAQItem] = Field(
        description="Useful FAQs retrieved for this scheme; empty list if none retrieved."
    )
    faqs_note: str = Field(
        description=(
            "Empty string when FAQs were retrieved (even if empty). Otherwise "
            "briefly say they were unavailable, failed, or not checked for this "
            "request."
        )
    )
    news: list[NewsItem] = Field(
        description="Relevant news retrieved for this scheme; empty list if none retrieved."
    )
    news_note: str = Field(
        description=(
            "Empty string when news was retrieved (even if empty). Otherwise "
            "briefly say it was unavailable, failed, or not checked for this "
            "request."
        )
    )
    source_notes: list[str] = Field(
        description=(
            "Conflicts, supplementary-source labels, or other source caveats "
            "for this scheme; empty list if none."
        )
    )
    sources: list[SourceRef] = Field(
        description=(
            "Sources supporting this scheme card: MyScheme details/documents/"
            "FAQs/news endpoints used, plus any external links."
        )
    )


class DiscoveryAnswer(BaseModel):
    """Final citizen-facing answer returned by the Discovery Agent."""

    summary: str = Field(
        description="Short plain-language overview answering the citizen's request."
    )
    schemes: list[SchemeCard] = Field(
        description=(
            "Recommended or relevant schemes, most relevant first. Empty list "
            "if no schemes were found or the request was not about finding schemes."
        )
    )
    next_steps: list[str] = Field(
        description="Practical next steps for the citizen; empty list if none."
    )
    notes: list[str] = Field(
        description=(
            "Overall caveats, failed searches/retrievals, or missing facts that "
            "apply across schemes; empty list if none."
        )
    )
    additional_sources: list[SourceRef] = Field(
        description=(
            "Sources not tied to a single scheme (e.g. external web research or "
            "general portal links); empty list if none."
        )
    )
    disclaimer: str = Field(
        description=(
            "Brief disclaimer that final eligibility rests with the implementing "
            "department."
        )
    )


class StageUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    calls: int = 0


class TokenUsage(BaseModel):
    """Gemini token usage for one agent run (server-attached, not model output)."""

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    llm_calls: int = 0
    stages: dict[str, StageUsage] = Field(default_factory=dict)


def attach_usage(answer: dict[str, Any], usage: dict[str, Any]) -> dict[str, Any]:
    """Attach server-measured token usage to a structured answer."""
    validated = TokenUsage.model_validate(usage)
    answer["usage"] = validated.model_dump(mode="json")
    return answer


_FENCE_PREFIX_RE = re.compile(r"^```(?:json)?\s*", re.IGNORECASE)
_FENCE_SUFFIX_RE = re.compile(r"\s*```$")


def _strip_code_fence(text: str) -> str:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = _FENCE_PREFIX_RE.sub("", raw, count=1)
        raw = _FENCE_SUFFIX_RE.sub("", raw, count=1)
    return raw.strip()


def parse_structured_answer(text: str) -> dict[str, Any]:
    """Parse and validate the synthesizer's JSON output.

    Tolerates a surrounding Markdown code fence or stray prose around one JSON
    object. Raises :class:`StructuredAnswerError` when the result does not
    match :class:`DiscoveryAnswer`.
    """
    raw = _strip_code_fence(text)
    if not raw:
        raise StructuredAnswerError("Synthesizer returned an empty response")

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        start = raw.find("{")
        end = raw.rfind("}")
        if start == -1 or end <= start:
            raise StructuredAnswerError(
                f"Synthesizer did not return JSON: {exc}"
            ) from exc
        try:
            data = json.loads(raw[start : end + 1])
        except json.JSONDecodeError as inner:
            raise StructuredAnswerError(
                f"Synthesizer did not return valid JSON: {inner}"
            ) from inner

    try:
        answer = DiscoveryAnswer.model_validate(data)
    except ValidationError as exc:
        raise StructuredAnswerError(
            f"Synthesizer JSON did not match the answer schema: {exc}"
        ) from exc
    return answer.model_dump(mode="json")


def fallback_answer(text: str) -> dict[str, Any]:
    """Wrap unparseable text in a valid answer object so the UI still works."""
    summary = (text or "").strip()
    notes: list[str] = []
    if summary:
        notes.append(
            "The final response could not be converted to the structured "
            "scheme format, so it is shown as plain text in the summary."
        )
    answer = DiscoveryAnswer(
        summary=summary or "The agent did not return an answer.",
        schemes=[],
        next_steps=[],
        notes=notes,
        additional_sources=[],
        disclaimer=DEFAULT_DISCLAIMER,
    )
    return answer.model_dump(mode="json")


def _text_list(items: list[str], ordered: bool = False) -> list[str]:
    lines: list[str] = []
    for index, item in enumerate(items or [], 1):
        marker = f"{index}. " if ordered else "- "
        lines.append(f"{marker}{item}")
    return lines


def _source_lines(sources: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for source in sources or []:
        if not isinstance(source, dict):
            continue
        label = str(source.get("label") or "Source").strip()
        url = str(source.get("url") or "").strip()
        endpoint = str(source.get("endpoint") or "").strip()
        retrieved_at = str(source.get("retrieved_at") or "").strip()
        lines.append(f"- {label}" + (f": {url}" if url else ""))
        if endpoint:
            lines.append(f"  - Endpoint: {endpoint}")
        if retrieved_at:
            lines.append(f"  - Retrieved at: {retrieved_at}")
    return lines


def answer_to_text(answer: dict[str, Any]) -> str:
    """Render a structured answer as readable Markdown/plain text.

    Used by the terminal chat loop and for saving answers in conversation
    history, where the model needs readable prior context.
    """
    lines: list[str] = []
    summary = str(answer.get("summary") or "").strip()
    if summary:
        lines.extend([summary, ""])

    for index, scheme in enumerate(answer.get("schemes") or [], 1):
        if not isinstance(scheme, dict):
            continue
        name = str(scheme.get("name") or "Scheme").strip()
        short_title = str(scheme.get("short_title") or "").strip()
        heading = f"## {index}. {name}"
        if short_title and short_title.lower() != name.lower():
            heading += f" ({short_title})"
        lines.append(heading)

        meta: list[str] = []
        if scheme.get("scheme_id"):
            meta.append(f"Scheme ID: {scheme['scheme_id']}")
        if scheme.get("myscheme_url"):
            meta.append(f"MyScheme page: {scheme['myscheme_url']}")
        if scheme.get("level"):
            meta.append(f"Level: {scheme['level']}")
        if scheme.get("scheme_for"):
            meta.append(f"For: {scheme['scheme_for']}")
        if meta:
            lines.append(" | ".join(meta))

        def section(title: str, body: list[str]) -> None:
            if body:
                lines.extend(["", f"**{title}**", *body])

        if scheme.get("why_it_may_fit"):
            section("Why it may fit", [str(scheme["why_it_may_fit"])])
        section("Key benefits", _text_list(scheme.get("benefits") or []))
        section("Eligibility", _text_list(scheme.get("eligibility") or []))
        section(
            "Missing information",
            _text_list(scheme.get("missing_information") or []),
        )
        documents_body = _text_list(scheme.get("required_documents") or [])
        if scheme.get("documents_note"):
            documents_body.append(str(scheme["documents_note"]))
        section("Required documents", documents_body)

        apply_body: list[str] = []
        if scheme.get("application_mode"):
            apply_body.append(f"Mode: {scheme['application_mode']}")
        apply_body.extend(
            _text_list(scheme.get("application_steps") or [], ordered=True)
        )
        section("How to apply", apply_body)

        faq_body: list[str] = []
        for faq in scheme.get("faqs") or []:
            if isinstance(faq, dict):
                faq_body.append(f"- Q: {faq.get('question') or ''}")
                faq_body.append(f"  A: {faq.get('answer') or ''}")
        if scheme.get("faqs_note"):
            faq_body.append(str(scheme["faqs_note"]))
        section("FAQs", faq_body)

        news_body: list[str] = []
        for item in scheme.get("news") or []:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "Update").strip()
            if item.get("url"):
                title += f" ({item['url']})"
            if item.get("published_at"):
                title += f" — {item['published_at']}"
            news_body.append(f"- {title}")
            if item.get("summary"):
                news_body.append(f"  {item['summary']}")
        if scheme.get("news_note"):
            news_body.append(str(scheme["news_note"]))
        section("News", news_body)

        section(
            "Source notes", _text_list(scheme.get("source_notes") or [])
        )
        section("Sources", _source_lines(scheme.get("sources") or []))
        lines.append("")

    next_steps = _text_list(answer.get("next_steps") or [], ordered=True)
    if next_steps:
        lines.extend(["## Next steps", *next_steps, ""])

    notes = _text_list(answer.get("notes") or [])
    if notes:
        lines.extend(["## Notes", *notes, ""])

    extra_sources = _source_lines(answer.get("additional_sources") or [])
    if extra_sources:
        lines.extend(["## Additional sources", *extra_sources, ""])

    disclaimer = str(answer.get("disclaimer") or "").strip()
    if disclaimer:
        lines.extend(["---", disclaimer])

    usage = answer.get("usage")
    if isinstance(usage, dict):
        bits = [
            f"input={usage.get('input_tokens', 0)}",
            f"output={usage.get('output_tokens', 0)}",
            f"total={usage.get('total_tokens', 0)}",
            f"model calls={usage.get('llm_calls', 0)}",
        ]
        stage_bits: list[str] = []
        stages = usage.get("stages")
        if isinstance(stages, dict):
            for name in ("planner", "executor", "synthesizer"):
                stage = stages.get(name)
                if isinstance(stage, dict):
                    stage_bits.append(
                        f"{name} {stage.get('total_tokens', 0)} tokens"
                    )
        usage_line = "Token usage: " + " · ".join(bits)
        if stage_bits:
            usage_line += " (" + ", ".join(stage_bits) + ")"
        lines.extend(["", usage_line])

    return "\n".join(lines).strip()
