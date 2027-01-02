"""The committed mock model (``scripts/mock_model.py``) the real-binary smoke points each CLI at: every protocol it speaks answers
one shell tool call first, then the reply once a tool result is in the request, and nothing it logs holds a key or a prompt."""
import importlib.util
import json
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("mock_model", ROOT / "scripts" / "mock_model.py")
mock_model = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mock_model)

SHELL = {"type": "object", "properties": {"cmd": {"type": "string"}, "yield_time_ms": {"type": "number"}}, "required": ["cmd"]}


@pytest.fixture()
def server(tmp_path):
    log = tmp_path / "mock.jsonl"
    srv = mock_model.serve(0, str(log))
    yield f"http://127.0.0.1:{srv.server_address[1]}", log
    srv.shutdown()


def post(url, body, key="canary-not-a-key"):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json",
                                                                              "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.headers.get("Content-Type", ""), r.read().decode()


def sse(text):
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ") and line != "data: [DONE]"]


def test_shell_args_follow_the_schema():
    assert mock_model.shell_args(SHELL) == {"cmd": mock_model.COMMAND}
    arr = {"properties": {"command": {"type": "array"}, "description": {"type": "string"}}, "required": ["command", "description"]}
    assert mock_model.shell_args(arr) == {"command": ["sh", "-c", mock_model.COMMAND], "description": "agents-office smoke"}
    assert mock_model.pick_tool([("read", {}), ("bash", SHELL)]) == ("bash", SHELL)
    assert mock_model.pick_tool([("read", {})]) is None


def test_responses_stream_a_tool_call_then_the_reply(server):
    url, log = server
    tools = [{"type": "function", "name": "exec_command", "parameters": SHELL}]
    ctype, text = post(f"{url}/v1/responses", {"stream": True, "input": [{"type": "message", "role": "user"}], "tools": tools})
    assert ctype.startswith("text/event-stream")
    frames = sse(text)
    assert frames[-1]["type"] == "response.completed"
    item = next(f["item"] for f in frames if f["type"] == "response.output_item.done")
    assert item["type"] == "function_call" and item["name"] == "exec_command"
    assert json.loads(item["arguments"]) == {"cmd": mock_model.COMMAND}
    done = {"stream": True, "tools": tools, "input": [{"type": "function_call_output", "call_id": item["call_id"], "output": "x"}]}
    item = next(f["item"] for f in sse(post(f"{url}/v1/responses", done)[1]) if f["type"] == "response.output_item.done")
    assert item["type"] == "message" and item["content"][0]["text"] == mock_model.REPLY
    logged = log.read_text()
    assert "canary-not-a-key" not in logged and [json.loads(x)["answer"] for x in logged.splitlines()] == ["tool:exec_command", "reply"]


def test_only_the_answer_to_a_tool_result_is_logged_as_the_reply(server):
    # a side request (a session title: no tools, no tool result) gets text too, but is not the final reply
    url, log = server
    post(f"{url}/v1/chat/completions", {"messages": [{"role": "user"}]})
    post(f"{url}/v1/chat/completions", {"messages": [{"role": "user"}, {"role": "tool"}]})
    assert [json.loads(x)["answer"] for x in log.read_text().splitlines()] == ["text", "reply"]


def test_chat_completions_streamed_and_not(server):
    url, _ = server
    tools = [{"type": "function", "function": {"name": "bash", "parameters": SHELL}}]
    chunks = sse(post(f"{url}/v1/chat/completions", {"stream": True, "messages": [{"role": "user"}], "tools": tools})[1])
    call = chunks[0]["choices"][0]["delta"]["tool_calls"][0]
    assert call["function"]["name"] == "bash" and chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"
    body = json.loads(post(f"{url}/v1/chat/completions", {"messages": [{"role": "user"}, {"role": "tool"}], "tools": tools})[1])
    assert body["choices"][0]["message"]["content"] == mock_model.REPLY and body["choices"][0]["finish_reason"] == "stop"


def test_gemini_stream_a_function_call_then_the_reply(server):
    url, _ = server
    tools = [{"functionDeclarations": [{"name": "run_command", "parameters": {"type": "object", "properties": {
        "CommandLine": {"type": "string"}, "Cwd": {"type": "string"}}, "required": ["CommandLine", "Cwd"]}}]}]
    frames = sse(post(f"{url}/v1beta/models/m:streamGenerateContent?alt=sse", {"contents": [{"parts": [{"text": "hi"}]}],
                                                                              "tools": tools})[1])
    call = frames[0]["candidates"][0]["content"]["parts"][0]["functionCall"]
    assert call["name"] == "run_command" and call["args"]["CommandLine"] == mock_model.COMMAND
    done = {"contents": [{"parts": [{"functionCall": call}]}, {"parts": [{"functionResponse": {"name": "run_command"}}]}],
            "tools": tools}
    body = json.loads(post(f"{url}/v1beta/models/m:generateContent", done)[1])
    assert body["candidates"][0]["content"]["parts"][0]["text"] == mock_model.REPLY


def test_models_and_unknown_paths(server):
    url, _ = server
    with urllib.request.urlopen(f"{url}/v1/models", timeout=10) as r:
        assert json.loads(r.read())["data"][0]["id"] == mock_model.MODEL
    with pytest.raises(urllib.error.HTTPError) as e:
        post(f"{url}/v1/nothing", {})
    assert e.value.code == 404
