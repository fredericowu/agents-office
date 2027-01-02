#!/usr/bin/env python3
"""A committed mock model: deterministic, local, no network, no secrets. The real-binary smoke (``scripts/cli_smoke.py
--real-session``) points a real CLI at it instead of a real model provider.

    python scripts/mock_model.py [--port N] [--log FILE]      serve on 127.0.0.1 (port 0: a free one, printed on stdout)

It speaks the three wire protocols the CLIs this repo smokes use, on any path prefix:

- OpenAI Responses (``POST .../responses``, streamed or not): Codex;
- OpenAI Chat Completions (``POST .../chat/completions``, streamed or not): OpenAI-compatible providers (OpenCode);
- Gemini (``POST .../models/<model>:generateContent`` and ``:streamGenerateContent``): Gemini API-key clients (Antigravity);

plus ``GET .../models`` (one model, ``mock-model``). Any API key is accepted and never logged or echoed.

Every session is the same two turns, so a real CLI fires its prompt, tool and stop hooks in a known order:

1. a request with no tool result in it: one call of the request's own shell tool (the first of ``SHELL_TOOLS`` it offers),
   its arguments built from that tool's schema, running ``COMMAND`` (``echo``: harmless, needs nothing);
2. a request that carries a tool result (or offers no shell tool): the text ``REPLY``, end of turn.

``--log`` appends one JSON line per request: method, path, protocol, the tool names offered and what was answered. Never a
header, a key or the prompt.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = "mock-model"
COMMAND = "echo agents-office-smoke"
REPLY = "agents-office smoke: done."
# Shell tools by preference: Codex (exec_command, shell), OpenCode (bash), Antigravity (run_command), Gemini CLI (run_shell_command).
SHELL_TOOLS = ("exec_command", "shell", "local_shell", "bash", "run_command", "run_shell_command")
CMD_KEYS = ("cmd", "command", "CommandLine", "commandLine", "command_line")


def shell_args(schema: dict | None, command: str = COMMAND) -> dict:
    """Arguments for a shell tool from its JSON schema: the command in its command property (an array one gets ``["sh", "-c",
    ...]``), every other required property a harmless value of its type."""
    props = (schema or {}).get("properties") or {}
    key = next((k for k in CMD_KEYS if k in props), next(iter(props), "command"))
    out: dict = {}
    for name in [key, *((schema or {}).get("required") or [])]:
        if name in out:
            continue
        p = props.get(name) or {}
        t = p.get("type")
        t = next((x for x in t if x != "null"), "string") if isinstance(t, list) else (t or "string")
        if name == key:
            out[name] = ["sh", "-c", command] if t == "array" else command
        elif "enum" in p and p["enum"]:
            out[name] = p["enum"][0]
        elif t == "boolean":
            out[name] = False
        elif t in ("number", "integer"):
            out[name] = 1000 if "ms" in name.lower() or "timeout" in name.lower() else 1
        elif t == "array":
            out[name] = []
        elif t == "object":
            out[name] = {}
        else:
            out[name] = "agents-office smoke"
    return out


def pick_tool(tools: list) -> tuple[str, dict | None] | None:
    """(name, parameters schema) of the preferred shell tool among ``(name, schema)`` pairs, or None."""
    by = {n: s for n, s in tools if n}
    name = next((n for n in SHELL_TOOLS if n in by), None)
    return (name, by[name]) if name else None


# ------------------------------------------------------------------------------------------------------- the three protocols

def responses_tools(body: dict) -> list:
    return [(t.get("name"), t.get("parameters")) for t in body.get("tools") or [] if isinstance(t, dict) and t.get("type") == "function"]


def responses_done(body: dict) -> bool:
    items = body.get("input")
    return isinstance(items, list) and any(isinstance(i, dict) and i.get("type", "").endswith("_call_output") for i in items)


def chat_tools(body: dict) -> list:
    out = []
    for t in body.get("tools") or []:
        f = t.get("function") if isinstance(t, dict) else None
        if isinstance(f, dict):
            out.append((f.get("name"), f.get("parameters")))
    return out


def chat_done(body: dict) -> bool:
    return any(isinstance(m, dict) and m.get("role") == "tool" for m in body.get("messages") or [])


def gemini_tools(body: dict) -> list:
    out = []
    for t in body.get("tools") or []:
        for f in (t.get("functionDeclarations") or t.get("function_declarations") or []) if isinstance(t, dict) else []:
            out.append((f.get("name"), f.get("parameters") or f.get("parametersJsonSchema") or f.get("parameters_json_schema")))
    return out


def gemini_done(body: dict) -> bool:
    return any(isinstance(p, dict) and ("functionResponse" in p or "function_response" in p)
               for c in body.get("contents") or [] if isinstance(c, dict) for p in c.get("parts") or [])


def answered(tool, done: bool) -> str:
    """What the log records: ``tool:<name>`` for the tool call, ``reply`` for the text answer to a tool result (the final reply),
    ``text`` for any other text answer (a side request with no shell tool, such as a session title)."""
    return f"tool:{tool[0]}" if tool else ("reply" if done else "text")


class Handler(BaseHTTPRequestHandler):
    server_version = "agents-office-mock-model/1"
    protocol_version = "HTTP/1.1"
    counter = 0
    lock = threading.Lock()

    def log_message(self, *args) -> None:   # the default logs to stderr per request; --log has what matters
        pass

    def _next_id(self) -> int:
        with Handler.lock:
            Handler.counter += 1
            return Handler.counter

    def _log(self, protocol: str, offered: list, answer: str) -> None:
        path = self.server.log_path   # type: ignore[attr-defined]
        if path:
            rec = {"method": self.command, "path": self.path.split("?")[0], "protocol": protocol,
                   "tools": sorted(n for n, _ in offered if n)[:50], "answer": answer}
            with Handler.lock, open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")

    def _json(self, code: int, obj: dict) -> None:
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _sse(self, frames: list) -> None:
        """``frames``: (event name or "", data dict or str). Sent then the connection closes."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        for event, data in frames:
            chunk = (f"event: {event}\n" if event else "") + "data: " + (data if isinstance(data, str) else json.dumps(data)) + "\n\n"
            self.wfile.write(chunk.encode())
            self.wfile.flush()
        self.close_connection = True

    def do_GET(self) -> None:
        path = self.path.split("?")[0].rstrip("/")
        if path.endswith("/models"):
            self._log("models", [], "list")
            return self._json(200, {"object": "list", "data": [{"id": MODEL, "object": "model", "created": 0, "owned_by": "mock"}],
                                    "models": [{"name": f"models/{MODEL}", "displayName": MODEL,
                                                "supportedGenerationMethods": ["generateContent", "streamGenerateContent"]}]})
        self._json(404, {"error": {"message": f"mock model: no GET {path}"}})

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._json(400, {"error": {"message": "mock model: body is not JSON"}})
        path = self.path.split("?")[0].rstrip("/")
        if path.endswith("/responses"):
            return self.answer_responses(body)
        if path.endswith("/chat/completions"):
            return self.answer_chat(body)
        if ":generateContent" in path or ":streamGenerateContent" in path:
            return self.answer_gemini(body, ":streamGenerateContent" in path)
        if path.endswith(":countTokens"):
            return self._json(200, {"totalTokens": 1})
        self._json(404, {"error": {"message": f"mock model: no POST {path}"}})

    # Codex
    def answer_responses(self, body: dict) -> None:
        offered = responses_tools(body)
        tool = None if responses_done(body) else pick_tool(offered)
        i = self._next_id()
        rid, model = f"resp_mock_{i}", body.get("model") or MODEL
        if tool:
            item = {"type": "function_call", "id": f"fc_mock_{i}", "call_id": f"call_mock_{i}", "name": tool[0],
                    "arguments": json.dumps(shell_args(tool[1])), "status": "completed"}
        else:
            item = {"type": "message", "id": f"msg_mock_{i}", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": REPLY, "annotations": []}]}
        self._log("responses", offered, answered(tool, responses_done(body)))
        usage = {"input_tokens": 1, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 1,
                 "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 2}
        resp = {"id": rid, "object": "response", "created_at": int(time.time()), "model": model, "status": "completed",
                "output": [item], "usage": usage}
        if not body.get("stream"):
            return self._json(200, resp)
        frames = [("response.created", {"type": "response.created", "response": {**resp, "status": "in_progress", "output": []}}),
                  ("response.output_item.added", {"type": "response.output_item.added", "output_index": 0,
                                                  "item": {**item, "status": "in_progress"}})]
        if not tool:
            frames.append(("response.output_text.delta", {"type": "response.output_text.delta", "item_id": item["id"],
                                                          "output_index": 0, "content_index": 0, "delta": REPLY}))
        frames += [("response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": item}),
                   ("response.completed", {"type": "response.completed", "response": resp})]
        self._sse(frames)

    # OpenCode (and any OpenAI-compatible client)
    def answer_chat(self, body: dict) -> None:
        offered = chat_tools(body)
        tool = None if chat_done(body) else pick_tool(offered)
        i = self._next_id()
        cid, model, created = f"chatcmpl-mock-{i}", body.get("model") or MODEL, int(time.time())
        self._log("chat", offered, answered(tool, chat_done(body)))
        call = {"index": 0, "id": f"call_mock_{i}", "type": "function",
                "function": {"name": tool[0], "arguments": json.dumps(shell_args(tool[1]))}} if tool else None
        finish = "tool_calls" if tool else "stop"
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        if not body.get("stream"):
            msg = {"role": "assistant", "content": None if tool else REPLY}
            if call:
                msg["tool_calls"] = [{k: v for k, v in call.items() if k != "index"}]
            return self._json(200, {"id": cid, "object": "chat.completion", "created": created, "model": model,
                                    "choices": [{"index": 0, "message": msg, "finish_reason": finish}], "usage": usage})
        base = {"id": cid, "object": "chat.completion.chunk", "created": created, "model": model}
        delta = {"role": "assistant", **({"content": None, "tool_calls": [call]} if call else {"content": REPLY})}
        self._sse([("", {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}),
                   ("", {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}], "usage": usage}),
                   ("", "[DONE]")])

    # Antigravity (and any Gemini API client)
    def answer_gemini(self, body: dict, stream: bool) -> None:
        offered = gemini_tools(body)
        tool = None if gemini_done(body) else pick_tool(offered)
        self._log("gemini", offered, answered(tool, gemini_done(body)))
        part = {"functionCall": {"name": tool[0], "args": shell_args(tool[1])}} if tool else {"text": REPLY}
        resp = {"candidates": [{"content": {"role": "model", "parts": [part]}, "finishReason": "STOP", "index": 0}],
                "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1, "totalTokenCount": 2},
                "modelVersion": MODEL}
        if stream:
            return self._sse([("", resp)])
        self._json(200, resp)


def serve(port: int = 0, log_path: str = "") -> ThreadingHTTPServer:
    """A running mock model on 127.0.0.1 (in a daemon thread). ``server.server_address[1]`` is its port."""
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    srv.log_path = log_path   # type: ignore[attr-defined]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="mock_model")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--log", default="")
    args = ap.parse_args(argv)
    srv = serve(args.port, args.log)
    print(srv.server_address[1], flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        srv.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
