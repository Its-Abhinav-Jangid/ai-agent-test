from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
import asyncio
import json
import logging
import os
from pathlib import Path
import sys
from typing import Any

from dotenv import load_dotenv
from google import genai
from google.genai import _mcp_utils, types
from google.genai import errors as genai_errors
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from pydantic import BaseModel, Field

from answer_schema import (
    DiscoveryAnswer,
    StructuredAnswerError,
    answer_to_text,
    attach_usage,
    fallback_answer,
    parse_structured_answer,
)
from prompts import (
    EXECUTOR_INSTRUCTION,
    PLANNER_INSTRUCTION_TEMPLATE,
    SYNTHESIZER_INSTRUCTION,
)


log = logging.getLogger("scheme_saathi")

MAX_AGENT_STEPS = 8
MAX_PLAN_TASKS = 6
MAX_SYNTHESIS_ATTEMPTS = 2
PLANNER_INSTRUCTION = PLANNER_INSTRUCTION_TEMPLATE.format(
    max_tasks=MAX_PLAN_TASKS
)
BASE_DIR = Path(__file__).resolve().parent
MYSCHEME_MCP_SCRIPT = BASE_DIR / "myscheme_mcp.py"

MAX_GEMINI_ATTEMPTS = 5
RETRY_INITIAL_DELAY_SECONDS = 3
RETRY_MAX_DELAY_SECONDS = 30
RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
RETRYABLE_ERROR_STATUSES = {
    "UNAVAILABLE",
    "RESOURCE_EXHAUSTED",
    "INTERNAL",
    "DEADLINE_EXCEEDED",
}


# ---------------------------------------------------------------------------
# Google GenAI MCP schema workaround
# ---------------------------------------------------------------------------

def _safe_filter_to_supported_schema(schema):
    """Filter a JSON schema to fields supported by google.genai types.JSONSchema.

    Workaround for a google-genai 3.12.0 bug: the original function recurses
    into "additionalProperties"/"items" assuming they are always dicts, but
    JSON Schema allows booleans there (Exa's tools use additionalProperties:
    false), which crashes with AttributeError.
    """
    if not isinstance(schema, dict):
        return schema

    supported_fields = set(types.JSONSchema.model_fields.keys()) | {
        "additionalProperties", "anyOf", "oneOf", "$defs", "$ref"
    }
    schema_field_names = ("items", "additionalProperties",
                          "additional_properties")
    list_schema_field_names = ("anyOf", "any_of", "oneOf", "one_of")
    dict_schema_field_names = ("properties", "defs", "$defs")

    filtered_schema = {}
    for field_name, field_value in schema.items():
        if field_name in schema_field_names:
            filtered_schema[field_name] = _safe_filter_to_supported_schema(
                field_value)
        elif field_name in list_schema_field_names:
            filtered_schema[field_name] = [
                _safe_filter_to_supported_schema(v) for v in field_value
            ]
        elif field_name in dict_schema_field_names:
            filtered_schema[field_name] = {
                key: _safe_filter_to_supported_schema(value)
                for key, value in field_value.items()
            }
        elif field_name in supported_fields:
            filtered_schema[field_name] = field_value

    return filtered_schema


def patch_mcp_schema_filter():
    """Apply the MCP schema workaround to the google-genai SDK."""
    _mcp_utils._filter_to_supported_schema = _safe_filter_to_supported_schema


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Config:
    gemini_api_key: str | None
    exa_api_key: str | None
    myscheme_api_key: str | None
    model: str
    exa_url: str
    myscheme_mcp_url: str | None


def load_config() -> Config:
    load_dotenv()
    return Config(
        gemini_api_key=os.getenv("GEMINI_API_KEY"),
        exa_api_key=os.getenv("EXA_API_KEY"),
        myscheme_api_key=os.getenv("MYSCHEME_API_KEY"),
        model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        exa_url=os.getenv("EXA_URL", "https://mcp.exa.ai/mcp"),
        myscheme_mcp_url=(
            (os.getenv("MYSCHEME_MCP_URL") or "").strip() or None
        ),
    )


# ---------------------------------------------------------------------------
# MCP session + tool logging
# ---------------------------------------------------------------------------

def log_tool_call(name: str, arguments: dict | None) -> None:
    log.info("MCP tool call: %s", name)
    log.info(
        "MCP tool arguments: %s",
        json.dumps(arguments or {}, indent=2, default=str),
    )


def log_tool_response(name: str, result) -> None:
    if hasattr(result, "model_dump"):
        payload = result.model_dump(mode="json", exclude_none=True)
    else:
        payload = result
    log.info(
        "MCP tool response [%s] (is_error=%s): %s",
        name,
        getattr(result, "is_error", None),
        json.dumps(payload, indent=2, default=str),
    )


class LoggingClientSession(ClientSession):
    """MCP ClientSession that logs every tool call and its response."""

    async def call_tool(self, name, arguments=None, **kwargs):
        log_tool_call(name, arguments)
        try:
            result = await super().call_tool(name, arguments, **kwargs)
        except Exception:
            log.exception("MCP tool call failed: %s", name)
            raise
        log_tool_response(name, result)
        return result


@asynccontextmanager
async def _open_initialized_session(read, write, label: str):
    async with LoggingClientSession(read, write) as session:
        await session.initialize()
        log.info("Connected to MCP server: %s", label)
        yield session


@asynccontextmanager
async def open_http_mcp_session(
    url: str, *, headers: dict[str, str] | None = None
):
    """Open a logged streamable-HTTP MCP session."""
    http_client = create_mcp_http_client(headers=headers)
    async with http_client:
        async with streamable_http_client(url, http_client=http_client) as (
            read,
            write,
        ):
            async with _open_initialized_session(read, write, url) as session:
                yield session


@asynccontextmanager
async def open_exa_session(config: Config):
    """Open the Exa web-research MCP session (supplementary source)."""
    if not config.exa_api_key:
        raise RuntimeError("EXA_API_KEY is not set in .env")
    async with open_http_mcp_session(
        config.exa_url, headers={"x-api-key": config.exa_api_key}
    ) as session:
        yield session


@asynccontextmanager
async def open_myscheme_session(config: Config):
    """Open the custom MyScheme MCP session (primary scheme source).

    Uses MYSCHEME_MCP_URL when configured; otherwise launches myscheme_mcp.py
    locally over stdio. The server-side MYSCHEME_API_KEY stays in the process
    environment and is never exposed to the model or browser.
    """
    if config.myscheme_mcp_url:
        async with open_http_mcp_session(config.myscheme_mcp_url) as session:
            yield session
    else:
        if not MYSCHEME_MCP_SCRIPT.is_file():
            raise RuntimeError(
                f"MyScheme MCP server script not found: {MYSCHEME_MCP_SCRIPT}"
            )
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(MYSCHEME_MCP_SCRIPT)],
            env=os.environ.copy(),
            cwd=str(BASE_DIR),
        )
        async with stdio_client(params) as (read, write):
            async with _open_initialized_session(
                read, write, "myscheme_mcp.py (stdio)"
            ) as session:
                yield session


@dataclass
class MCPToolRegistry:
    """Gemini tool declarations plus routing back to their MCP sessions."""

    declarations: list[types.Tool]
    sessions: dict[str, ClientSession]

    async def call_tool(self, name: str, arguments: dict):
        session = self.sessions.get(name)
        if session is None:
            raise LookupError(f"Unknown MCP tool: {name}")
        return await session.call_tool(name, arguments)


async def load_mcp_tools(
    sessions: dict[str, ClientSession],
) -> MCPToolRegistry:
    """Load tools from each MCP session and map every tool to its session."""
    declarations: list[types.Tool] = []
    routes: dict[str, ClientSession] = {}
    for label, session in sessions.items():
        tools_result = await session.list_tools()
        names: list[str] = []
        for tool in tools_result.tools:
            gemini_tool = _mcp_utils.mcp_to_gemini_tool(tool)
            declarations.append(gemini_tool)
            for decl in gemini_tool.function_declarations or []:
                if not decl.name:
                    continue
                if decl.name in routes:
                    raise RuntimeError(
                        f"Duplicate MCP tool name {decl.name!r} from {label}"
                    )
                routes[decl.name] = session
                names.append(decl.name)
        log.info(
            "Loaded %d MCP tool(s) from %s: %s",
            len(names),
            label,
            ", ".join(names),
        )
    if not routes:
        log.warning("No MCP tools available")
    return MCPToolRegistry(declarations=declarations, sessions=routes)


# ---------------------------------------------------------------------------
# Structured output models
# ---------------------------------------------------------------------------

class PlanResponse(BaseModel):
    tasks: list[str] = Field(
        description="Ordered list of concrete tasks needed to fulfill the request"
    )


@dataclass
class PlanTask:
    id: int
    description: str
    status: str = "pending"


# ---------------------------------------------------------------------------
# Gemini requests with retry on temporary failures
# ---------------------------------------------------------------------------

def _is_retryable_api_error(exc: genai_errors.APIError) -> bool:
    code = getattr(exc, "code", None)
    status = getattr(exc, "status", None)
    return code in RETRYABLE_STATUS_CODES or status in RETRYABLE_ERROR_STATUSES


async def generate_content_with_retry(
    client,
    *,
    model: str,
    contents,
    config: types.GenerateContentConfig,
):
    """Call Gemini generate_content, retrying temporary/overload errors.

    Retries 5xx/429 responses (e.g. 503 UNAVAILABLE) with exponential backoff:
    3s, 6s, 12s, 24s. Non-retryable errors (bad request, auth, etc.) are raised
    immediately.
    """
    delay = RETRY_INITIAL_DELAY_SECONDS
    for attempt in range(1, MAX_GEMINI_ATTEMPTS + 1):
        try:
            return await client.aio.models.generate_content(
                model=model,
                contents=contents,
                config=config,
            )
        except genai_errors.APIError as exc:
            if (
                not _is_retryable_api_error(exc)
                or attempt == MAX_GEMINI_ATTEMPTS
            ):
                raise
            log.warning(
                "Gemini request failed (%s %s) on attempt %d/%d; retrying in %ss",
                getattr(exc, "code", "?"),
                getattr(exc, "status", "?"),
                attempt,
                MAX_GEMINI_ATTEMPTS,
                delay,
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, RETRY_MAX_DELAY_SECONDS)


class UsageTracker:
    """Aggregates Gemini token usage across one agent run."""

    def __init__(self) -> None:
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0
        self.llm_calls = 0
        self.stages: dict[str, dict[str, int]] = {}

    @staticmethod
    def _stage_name(label: str) -> str:
        return "executor" if label.startswith("agent step") else label

    def add(self, usage, label: str) -> None:
        prompt = int(getattr(usage, "prompt_token_count", None) or 0)
        candidates = int(getattr(usage, "candidates_token_count", None) or 0)
        total = int(getattr(usage, "total_token_count", None) or 0)
        if not total:
            total = prompt + candidates

        stage = self.stages.setdefault(
            self._stage_name(label),
            {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "calls": 0},
        )
        stage["input_tokens"] += prompt
        stage["output_tokens"] += candidates
        stage["total_tokens"] += total
        stage["calls"] += 1

        self.input_tokens += prompt
        self.output_tokens += candidates
        self.total_tokens += total
        self.llm_calls += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "llm_calls": self.llm_calls,
            "stages": {name: dict(stats) for name, stats in self.stages.items()},
        }


# ---------------------------------------------------------------------------
# Agent: planning
# ---------------------------------------------------------------------------

def _content_text(content: types.Content) -> str:
    if not content.parts:
        return ""
    return "\n".join(part.text for part in content.parts if part.text)


def _format_history(history: list[types.Content]) -> str:
    lines = []
    for content in history:
        role = "User" if content.role == "user" else "Assistant"
        text = _content_text(content)
        if text:
            lines.append(f"{role}: {text}")
    return "\n\n".join(lines)


def log_plan(tasks: list[PlanTask]) -> None:
    log.info("Plan (%d task%s):", len(tasks), "" if len(tasks) == 1 else "s")
    for task in tasks:
        log.info("  [%s] %d. %s", task.status, task.id, task.description)


def log_task(task: PlanTask) -> None:
    log.info("Task %d [%s]: %s", task.id, task.status, task.description)


async def create_plan(
    client,
    config: Config,
    history: list[types.Content],
    user_request: str,
    usage: UsageTracker | None = None,
) -> list[PlanTask]:
    """Ask the model to break the user request into ordered tasks."""
    prompt_parts = []
    if history:
        prompt_parts.append(
            f"Conversation so far:\n{_format_history(history)}"
        )
    prompt_parts.append(f"User request:\n{user_request}")
    prompt_parts.append("Create an ordered task plan for this request.")
    prompt = "\n\n".join(prompt_parts)

    response = await generate_content_with_retry(
        client,
        model=config.model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=PLANNER_INSTRUCTION,
            response_mime_type="application/json",
            response_schema=PlanResponse,
            temperature=0.2,
        ),
    )
    log_usage(response, "planner", usage)

    descriptions: list[str] = []
    try:
        parsed = PlanResponse.model_validate_json(response.text or "{}")
        descriptions = [t.strip() for t in parsed.tasks if t and t.strip()]
    except Exception:
        log.exception("Failed to parse planner response; falling back to one task")
        log.info("Raw planner response: %r", response.text)

    descriptions = descriptions[:MAX_PLAN_TASKS]
    if not descriptions:
        descriptions = [user_request]

    return [
        PlanTask(id=index, description=description)
        for index, description in enumerate(descriptions, start=1)
    ]


# ---------------------------------------------------------------------------
# Agent: execution loop
# ---------------------------------------------------------------------------

def log_usage(
    response, label: str, tracker: UsageTracker | None = None
) -> None:
    usage = getattr(response, "usage_metadata", None)
    if not usage:
        return
    if tracker is not None:
        tracker.add(usage, label)
    log.info(
        "%s tokens: input=%s output=%s",
        label,
        usage.prompt_token_count,
        usage.candidates_token_count,
    )


def _get_model_content(response) -> types.Content | None:
    if response.candidates and response.candidates[0].content:
        return response.candidates[0].content
    return None


def _get_function_calls(response) -> list[types.FunctionCall]:
    content = _get_model_content(response)
    if not content or not content.parts:
        return []
    return [part.function_call for part in content.parts if part.function_call]


def _serialize_tool_result(result):
    if hasattr(result, "model_dump"):
        return result.model_dump(mode="json", exclude_none=True)
    return result


async def run_agent_loop(
    client,
    config: Config,
    tools: MCPToolRegistry,
    contents: list[types.Content],
    max_steps: int = MAX_AGENT_STEPS,
    usage: UsageTracker | None = None,
) -> str:
    """Run the tool-calling loop until the model produces a final text answer.

    Each iteration sends the conversation to Gemini. If the model requests
    tools, the calls are routed through the MCP registry, their responses are
    appended as function responses, and the loop continues. When the model
    returns a response with no tool calls, that text is returned.
    """
    for step in range(1, max_steps + 1):
        response = await generate_content_with_retry(
            client,
            model=config.model,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=EXECUTOR_INSTRUCTION,
                tools=tools.declarations,
            ),
        )
        log_usage(response, f"agent step {step}", usage)

        model_content = _get_model_content(response)
        function_calls = _get_function_calls(response)

        if not function_calls:
            return response.text or ""

        if model_content:
            contents.append(model_content)

        response_parts: list[types.Part] = []
        for call in function_calls:
            name = call.name or ""
            args = dict(call.args or {})
            log.info("Step %d: executing tool %s", step, name)
            try:
                result = await tools.call_tool(name, args)
                payload = _serialize_tool_result(result)
                is_error = getattr(result, "is_error", False)
                function_response = (
                    {"error": payload} if is_error else {"result": payload}
                )
            except Exception as exc:
                log.exception("Tool %s failed", name)
                function_response = {"error": str(exc)}

            response_parts.append(
                types.Part.from_function_response(
                    name=name,
                    response=function_response,
                    id=call.id,
                )
            )

        contents.append(types.Content(role="user", parts=response_parts))

    log.warning("Agent loop hit max steps (%d) without a final answer", max_steps)
    return "(agent loop reached maximum steps without a final answer)"


# ---------------------------------------------------------------------------
# Agent: orchestration
# ---------------------------------------------------------------------------

async def synthesize_answer(
    client,
    config: Config,
    user_request: str,
    results: list[tuple[PlanTask, str]],
    usage: UsageTracker | None = None,
) -> dict[str, Any]:
    """Combine task results into a structured final answer.

    Asks Gemini for JSON matching ``DiscoveryAnswer`` so every scheme card has
    the same fields. Invalid JSON is retried once, then wrapped as plain text
    in a valid fallback object so the UI still renders something.
    """
    lines = [f"User request: {user_request}", "", "Task results:"]
    for task, result in results:
        lines.append(f"Task {task.id}: {task.description}")
        lines.append(f"Result: {result}")
        lines.append("")
    contents = "\n".join(lines)

    generation_config = types.GenerateContentConfig(
        system_instruction=SYNTHESIZER_INSTRUCTION,
        response_mime_type="application/json",
        response_schema=DiscoveryAnswer,
        max_output_tokens=8192,
    )

    raw = ""
    last_error: Exception | None = None
    for attempt in range(1, MAX_SYNTHESIS_ATTEMPTS + 1):
        response = await generate_content_with_retry(
            client,
            model=config.model,
            contents=contents,
            config=generation_config,
        )
        log_usage(response, "synthesizer", usage)
        raw = response.text or ""
        try:
            answer = parse_structured_answer(raw)
            log.debug(
                "Structured answer: %d scheme(s)", len(answer.get("schemes") or [])
            )
            return answer
        except StructuredAnswerError as exc:
            last_error = exc
            log.warning(
                "Synthesizer attempt %d/%d returned invalid structured JSON: %s",
                attempt,
                MAX_SYNTHESIS_ATTEMPTS,
                exc,
            )
            if attempt < MAX_SYNTHESIS_ATTEMPTS:
                contents = (
                    f"{contents}\n\nYour previous response was not valid JSON "
                    "matching the schema. Return only the JSON object."
                )

    log.error("Synthesizer could not produce structured JSON: %s", last_error)
    return fallback_answer(raw)


async def run_agent(
    client,
    config: Config,
    history: list[types.Content],
    user_request: str,
) -> dict[str, Any]:
    """Plan tasks, execute each with a tool-calling loop, then synthesize.

    MyScheme is always connected as the primary scheme source. Exa is attached
    when configured and reachable, serving only as a supplementary source.
    Returns the structured final answer (see ``answer_schema.DiscoveryAnswer``)
    with server-measured Gemini token usage attached under ``usage``.
    """
    tracker = UsageTracker()
    tasks = await create_plan(client, config, history, user_request, tracker)
    log_plan(tasks)

    results: list[tuple[PlanTask, str]] = []
    async with AsyncExitStack() as stack:
        sessions: dict[str, ClientSession] = {
            "myscheme": await stack.enter_async_context(
                open_myscheme_session(config)
            )
        }
        if config.exa_api_key:
            try:
                sessions["exa"] = await stack.enter_async_context(
                    open_exa_session(config)
                )
            except Exception:
                log.exception(
                    "Exa MCP unavailable; continuing with MyScheme tools only"
                )
        else:
            log.warning(
                "EXA_API_KEY is not set; external web research is disabled. "
                "Using MyScheme tools only."
            )

        tools = await load_mcp_tools(sessions)
        contents: list[types.Content] = [
            *history,
            types.Content(role="user", parts=[types.Part(text=user_request)]),
        ]

        for task in tasks:
            task.status = "in_progress"
            log_task(task)
            contents.append(types.Content(
                role="user",
                parts=[types.Part(text=(
                    f"Task {task.id} of {len(tasks)}: {task.description}\n"
                    "Complete this task now using the available tools when needed, "
                    "then report the result concisely."
                ))],
            ))
            task_result = await run_agent_loop(
                client, config, tools, contents, usage=tracker
            )
            task.status = "done"
            log_task(task)
            results.append((task, task_result))

    answer = await synthesize_answer(
        client, config, user_request, results, usage=tracker
    )
    return attach_usage(answer, tracker.to_dict())


# ---------------------------------------------------------------------------
# Conversation loop
# ---------------------------------------------------------------------------

async def chat_loop(client, config: Config, messages: list[types.Content]):
    while True:
        try:
            user_input = input("You: ")
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if not user_input.strip():
            continue

        try:
            answer = await run_agent(client, config, messages, user_input)
        except genai_errors.APIError as exc:
            log.error("Agent request failed after retries: %s", exc)
            print(
                "Sorry, the Gemini API is temporarily unavailable. "
                "Please try again in a moment."
            )
            continue
        except Exception:
            log.exception("Agent request failed")
            print(
                "Sorry, something went wrong while processing your request. "
                "Please try again."
            )
            continue

        answer_text = answer_to_text(answer)
        print(answer_text)

        messages.append(types.Content(
            role="user",
            parts=[types.Part(text=user_input)],
        ))
        messages.append(types.Content(
            role="model",
            parts=[types.Part(text=answer_text)],
        ))


async def main():
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    log.setLevel(logging.INFO)
    patch_mcp_schema_filter()
    config = load_config()
    client = genai.Client(api_key=config.gemini_api_key)
    messages: list[types.Content] = []
    await chat_loop(client, config, messages)


if __name__ == "__main__":
    asyncio.run(main())
