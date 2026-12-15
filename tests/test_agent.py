"""eisen-agent against a scripted OpenAI-compatible model, and the server over streamable HTTP."""

import asyncio
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx2
from mcp import Client

from eisen.agent import LLM, Agent, explain, inline_refs
from eisen.server import server

ROOT = Path(__file__).resolve().parents[1]


class ScriptedModel:
    """Answers chat-completions requests from a list of replies and records what it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        self.requests.append(body)
        return httpx2.Response(200, json={"choices": [{"message": self.replies.pop(0)}]})


def tool_call(name, args, call_id="c1"):
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": call_id, "type": "function", "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}]}


def run_agent(model, prompt, **kw):
    llm = LLM(base_url="http://llm.test/v1", model="test-model", api_key="k", transport=httpx2.MockTransport(model.handler))

    async def go():
        async with Client(server) as c:
            agent = Agent(llm, c, log=lambda s: None, **kw)
            await agent.start()
            return agent, await agent.ask(prompt)
    return asyncio.run(go())


def test_agent_runs_tools_and_sends_images(drawings):
    path = str(drawings["mounting_plate"][0])
    model = ScriptedModel([
        tool_call("open_drawing", {"path": path}),
        tool_call("get_text", '{"path": ', "c2"),            # broken JSON: the model is told and tries again
        tool_call("get_text", {"path": path, "contains": "S235"}, "c3"),
        {"role": "assistant", "content": "Material S235JR."},
    ])
    agent, answer = run_agent(model, "What is the material?")
    assert answer == "Material S235JR."
    first = model.requests[0]
    assert first["model"] == "test-model" and first["messages"][0]["role"] == "system"
    assert "Never guess a number" in first["messages"][0]["content"]
    names = {t["function"]["name"] for t in first["tools"]}
    assert {"open_drawing", "check_part", "export_dxf"} <= names
    check = next(t for t in first["tools"] if t["function"]["name"] == "check_part")
    assert "$defs" in check["function"]["parameters"]  # sent as is unless --inline-refs
    # open_drawing: text as the tool result, the overview image in a user message after it
    second = model.requests[1]["messages"]
    tool_msg = next(m for m in second if m["role"] == "tool")
    assert tool_msg["tool_call_id"] == "c1" and '"circles": 4' in tool_msg["content"]
    assert second[-1]["role"] == "user" and second[-1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    third = model.requests[2]["messages"]
    assert third[-1]["role"] == "tool" and "not valid JSON" in third[-1]["content"]
    last = model.requests[3]["messages"]
    assert '"S235JR"' in last[-1]["content"]


def test_agent_without_images_and_old_images_dropped(drawings):
    path = str(drawings["mounting_plate"][0])
    model = ScriptedModel([tool_call("view_region", {"path": path}), {"role": "assistant", "content": "ok"}])
    agent, _ = run_agent(model, "look", images=False, inline=True)
    assert "$ref" not in json.dumps(model.requests[0]["tools"])
    sent = model.requests[1]["messages"]
    assert "receives no images" in sent[0]["content"]
    assert all(not isinstance(m["content"], list) for m in sent)
    assert "image(s) left out" in sent[-1]["content"]

    calls = [tool_call("view_region", {"path": path}, f"v{i}") for i in range(3)]
    model = ScriptedModel(calls + [{"role": "assistant", "content": "ok"}])
    agent, _ = run_agent(model, "look", keep_images=1)
    kept = [p for m in agent.messages if isinstance(m["content"], list) for p in m["content"] if p["type"] == "image_url"]
    assert len(kept) == 1


def test_inline_refs():
    s = {"$defs": {"A": {"type": "object", "properties": {"b": {"$ref": "#/$defs/B"}}}, "B": {"type": "number"}},
         "type": "object", "properties": {"a": {"$ref": "#/$defs/A", "description": "an A"}}}
    assert inline_refs(s) == {"type": "object", "properties": {"a": {"type": "object", "description": "an A",
                                                                      "properties": {"b": {"type": "number"}}}}}


def test_http_server(drawings):
    """`eisen-mcp --http` serves the same tools to clients that connect by URL."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "eisen.server", "--http", "--port", str(port)], cwd=ROOT,
                            stderr=subprocess.PIPE)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)

        async def go():
            async with Client(f"http://127.0.0.1:{port}/mcp") as c:
                tools = {t.name for t in (await c.list_tools()).tools}
                res = await c.call_tool("get_text", {"path": str(drawings["mounting_plate"][0]), "contains": "S235"})
                return tools, res
        tools, res = asyncio.run(go())
        assert "open_drawing" in tools
        assert json.loads(res.content[0].text.splitlines()[1])["text"] == "S235JR"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_errors_are_explained_even_inside_exception_groups():
    """The MCP client wraps errors in exception groups; the user must still get one clear line."""
    wrapped = BaseExceptionGroup("tg", [BaseExceptionGroup("tg", [httpx2.ReadTimeout("timed out")])])
    assert "did not answer within 600 s" in explain(wrapped, "http://x/v1", 600)
    assert "can't reach http://x/v1" in explain(httpx2.ConnectError("refused"), "http://x/v1", 600)
    assert explain(BaseExceptionGroup("tg", [ValueError("bug")]), "http://x/v1", 600) is None
