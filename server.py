"""Minimal web server exposing main.py's research agent through a web UI.

Uses only the Python standard library plus the project's existing dependencies.
Run with:  python server.py [--host 127.0.0.1] [--port 8000]
"""

import argparse
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import mimetypes
import os
from pathlib import Path
import queue
import threading
import time
import uuid
from urllib.parse import unquote, urlparse

from google import genai
from google.genai import types

import main


WEB_ROOT = (Path(__file__).resolve().parent / "web").resolve()

server_log = logging.getLogger("web")
agent_logger = logging.getLogger("scheme_saathi")

CONFIG = main.load_config()

# run_id -> queue of SSE events
runs: dict[str, queue.Queue] = {}
runs_lock = threading.Lock()

# session_id -> conversation history (list[types.Content])
sessions: dict[str, list[types.Content]] = {}
sessions_lock = threading.Lock()


class QueueLogHandler(logging.Handler):
    """Pushes formatted log records into a per-run queue (for SSE)."""

    def __init__(self, event_queue: queue.Queue):
        super().__init__()
        self.event_queue = event_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.event_queue.put({
                "type": "log",
                "level": record.levelname,
                "message": record.getMessage(),
                "time": time.strftime(
                    "%H:%M:%S", time.localtime(record.created)
                ),
            })
        except Exception:
            pass


def _run_agent_worker(
    run_id: str,
    session_id: str,
    message: str,
    api_key: str | None = None,
) -> None:
    """Background thread: execute one agent turn and stream events to its queue."""
    event_queue = runs[run_id]
    handler = QueueLogHandler(event_queue)
    handler.setLevel(logging.INFO)
    agent_logger.addHandler(handler)

    try:
        effective_api_key = (api_key or CONFIG.gemini_api_key or "").strip()
        if not effective_api_key:
            raise ValueError(
                "No Gemini API key configured. Add a custom key in the UI "
                "or set GEMINI_API_KEY on the server."
            )

        with sessions_lock:
            history = list(sessions.get(session_id, []))

        client = genai.Client(api_key=effective_api_key)
        answer = asyncio.run(
            main.run_agent(client, CONFIG, history, message)
        )
        answer_text = main.answer_to_text(answer)

        with sessions_lock:
            session = sessions.setdefault(session_id, [])
            session.append(types.Content(
                role="user",
                parts=[types.Part(text=message)],
            ))
            session.append(types.Content(
                role="model",
                parts=[types.Part(text=answer_text)],
            ))

        event_queue.put({"type": "answer", "content": answer})
    except Exception as exc:
        agent_logger.exception("Agent run failed")
        event_queue.put({
            "type": "error",
            "message": f"{type(exc).__name__}: {exc}",
        })
    finally:
        agent_logger.removeHandler(handler)
        event_queue.put({"type": "done"})


class AgentRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # -- helpers -----------------------------------------------------------

    def log_message(self, fmt, *args):
        server_log.debug("%s - %s", self.address_string(), fmt % args)

    def _send_json(self, payload, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json({"error": message}, status=status)

    def _read_json_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(min(length, 1_000_000)) if length else b""
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _serve_static(self, url_path: str) -> None:
        rel = unquote(url_path)
        if rel == "/":
            rel = "/index.html"
        candidate = (WEB_ROOT / rel.lstrip("/")).resolve()
        if (
            candidate == WEB_ROOT
            or WEB_ROOT not in candidate.parents
            or not candidate.is_file()
        ):
            self._send_error_json(404, "Not found")
            return

        content_type = (
            mimetypes.guess_type(candidate.name)[0]
            or "application/octet-stream"
        )
        if content_type.startswith("text/") or content_type in (
            "application/javascript",
            "application/json",
        ):
            content_type += "; charset=utf-8"

        data = candidate.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    # -- SSE ---------------------------------------------------------------

    def _stream_run_events(self, run_id: str) -> None:
        with runs_lock:
            event_queue = runs.get(run_id)
        if event_queue is None:
            self._send_error_json(404, "Unknown run")
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        try:
            while True:
                try:
                    event = event_queue.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    continue

                payload = json.dumps(event, ensure_ascii=False)
                self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()

                if event.get("type") == "done":
                    break
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            server_log.warning("SSE client disconnected for run %s", run_id)
        finally:
            if event_queue.empty():
                with runs_lock:
                    runs.pop(run_id, None)

    # -- HTTP methods ------------------------------------------------------

    def do_GET(self):
        url_path = urlparse(self.path).path

        if url_path == "/api/health":
            self._send_json({
                "status": "ok",
                "model": CONFIG.model,
                "gemini_key_set": bool(CONFIG.gemini_api_key),
                "exa_key_set": bool(CONFIG.exa_api_key),
                "myscheme_key_set": bool(CONFIG.myscheme_api_key),
                "myscheme_mcp_url": CONFIG.myscheme_mcp_url or "stdio",
            })
            return

        if url_path.startswith("/api/runs/") and url_path.endswith("/events"):
            run_id = url_path[len("/api/runs/"): -len("/events")].strip("/")
            self._stream_run_events(run_id)
            return

        if url_path.startswith("/api/"):
            self._send_error_json(404, "Not found")
            return

        self._serve_static(url_path)

    def do_POST(self):
        url_path = urlparse(self.path).path

        if url_path == "/api/chat":
            self._handle_chat()
            return
        if url_path == "/api/reset":
            self._handle_reset()
            return

        self._send_error_json(404, "Not found")

    def _handle_chat(self):
        try:
            body = self._read_json_body()
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_error_json(400, "Invalid JSON body")
            return

        message = str(body.get("message") or "").strip()
        if not message:
            self._send_error_json(400, "Message is required")
            return

        raw_api_key = body.get("gemini_api_key")
        custom_api_key: str | None = None
        if raw_api_key is not None:
            if not isinstance(raw_api_key, str):
                self._send_error_json(400, "Invalid gemini_api_key")
                return
            candidate = raw_api_key.strip()
            if candidate:
                if len(candidate) > 512 or any(ch.isspace() for ch in candidate):
                    self._send_error_json(400, "Invalid gemini_api_key format")
                    return
                custom_api_key = candidate

        if not (custom_api_key or CONFIG.gemini_api_key):
            self._send_error_json(
                400,
                "No Gemini API key configured. Add a custom key in the UI "
                "or set GEMINI_API_KEY on the server.",
            )
            return

        session_id = str(body.get("session_id") or "").strip() or uuid.uuid4().hex
        run_id = uuid.uuid4().hex

        event_queue: queue.Queue = queue.Queue()
        with runs_lock:
            runs[run_id] = event_queue

        worker = threading.Thread(
            target=_run_agent_worker,
            args=(run_id, session_id, message, custom_api_key),
            daemon=True,
        )
        worker.start()

        self._send_json({"run_id": run_id, "session_id": session_id})

    def _handle_reset(self):
        try:
            body = self._read_json_body()
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_error_json(400, "Invalid JSON body")
            return

        session_id = str(body.get("session_id") or "").strip()
        if session_id:
            with sessions_lock:
                sessions.pop(session_id, None)
        self._send_json({"ok": True})


class AgentHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main_server():
    parser = argparse.ArgumentParser(description="Web UI server for the research agent")
    parser.add_argument("--host", default=os.getenv("HOST", "127.0.0.1"))
    parser.add_argument(
        "--port", type=int, default=int(os.getenv("PORT", "8000"))
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    agent_logger.setLevel(logging.INFO)
    main.patch_mcp_schema_filter()

    if not CONFIG.gemini_api_key:
        server_log.warning("GEMINI_API_KEY is not set; requests will fail.")
    if not CONFIG.exa_api_key:
        server_log.warning(
            "EXA_API_KEY is not set; external web research is disabled."
        )
    if not CONFIG.myscheme_api_key:
        server_log.warning(
            "MYSCHEME_API_KEY is not set; MyScheme news will be unavailable "
            "(search, details, documents and FAQs still work)."
        )

    httpd = AgentHTTPServer((args.host, args.port), AgentRequestHandler)
    shown_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    print(f"Agent web UI running at http://{shown_host}:{args.port}")
    print(f"Model: {CONFIG.model}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main_server()
