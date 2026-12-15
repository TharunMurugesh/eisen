"""Drive the eisen tools with any LLM that speaks the OpenAI chat-completions API.

Local servers (Ollama, LM Studio, llama.cpp, vLLM) and hosted ones (OpenAI, OpenRouter, Gemini's
OpenAI-compatible endpoint, and others) all accept the same request, so one loop serves them all:

    eisen-agent "Read samples/mounting_plate.pdf and export it to DXF" \\
        --base-url http://localhost:11434/v1 --model qwen3-vl:8b

The agent connects to the eisen MCP server (in-process by default, or over HTTP with --mcp-url),
offers its tools to the model, runs the calls the model makes and sends back the results. Images
the tools return go back as a user message, because the chat-completions API only allows text in
tool results. The model must support tool calls; to read drawings it should also accept images.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import logging
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx2
from mcp import Client

DEFAULT_BASE_URL = "http://localhost:11434/v1"  # Ollama


@dataclass
class LLM:
    """An OpenAI-compatible chat-completions endpoint."""
    base_url: str
    model: str
    api_key: str | None = None
    temperature: float | None = 0.0
    timeout: float = 600.0
    transport: httpx2.AsyncBaseTransport | None = None  # tests pass a mock

    async def chat(self, messages: list[dict], tools: list[dict]) -> dict:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "tools": tools}
        if self.temperature is not None:
            body["temperature"] = self.temperature
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        async with httpx2.AsyncClient(timeout=self.timeout, transport=self.transport) as http:
            r = await http.post(self.base_url.rstrip("/") + "/chat/completions", json=body, headers=headers)
        if r.status_code >= 400:
            raise RuntimeError(f"{self.base_url} answered {r.status_code}: {r.text[:500]}")
        return r.json()["choices"][0]["message"]


def inline_refs(schema: dict) -> dict:
    """Replace $ref with the definitions they point to, for servers that reject or ignore $defs.
    It makes the tool definitions about 1.7 times larger, so it is off unless asked for."""
    defs = schema.get("$defs", {})

    def walk(node, expanding=()):
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                name = ref.split("/")[-1]
                if name in expanding:  # a recursive definition has no finite inline form
                    raise ValueError(f"schema refers to itself through {name}; it can't be inlined")
                merged = {**copy.deepcopy(defs[name]), **{k: v for k, v in node.items() if k != "$ref"}}
                return walk(merged, expanding + (name,))
            return {k: walk(v, expanding) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [walk(v, expanding) for v in node]
        return node

    return walk(schema)


def openai_tools(mcp_tools, inline: bool = False) -> list[dict]:
    return [{"type": "function", "function": {"name": t.name, "description": t.description or "",
                                              "parameters": inline_refs(t.input_schema) if inline else t.input_schema}}
            for t in mcp_tools]


@dataclass
class Agent:
    llm: LLM
    client: Client
    images: bool = True          # send tool images to the model; turn off for text-only models
    inline: bool = False         # inline $ref in tool schemas, for servers that reject $defs
    keep_images: int = 3         # older images are replaced by a note, to keep the context small
    max_steps: int = 80          # model turns per user message
    log: Callable[[str], None] = lambda s: print(s, file=sys.stderr)
    messages: list[dict] = field(default_factory=list)
    tools: list[dict] = field(default_factory=list)

    async def start(self):
        self.tools = openai_tools((await self.client.list_tools()).tools, self.inline)
        system = self.client.instructions or ""
        if not self.images:
            system += ("\nThis model receives no images: tool images are left out. Work from get_text and get_geometry, "
                       "and say so in the report.")
        self.messages = [{"role": "system", "content": system}]

    async def ask(self, text: str) -> str:
        """Send one user message and run tool calls until the model answers in text."""
        self.messages.append({"role": "user", "content": text})
        for _ in range(self.max_steps):
            msg = await self.llm.chat(self.messages, self.tools)
            calls = msg.get("tool_calls") or []
            self.messages.append({"role": "assistant", "content": msg.get("content") or "",
                                  **({"tool_calls": calls} if calls else {})})
            if not calls:
                return msg.get("content") or ""
            pictures = []
            for i, call in enumerate(calls):
                name = call["function"]["name"]
                call_id = call.get("id") or f"call_{len(self.messages)}_{i}"
                call["id"] = call_id
                text_out, imgs = await self._run_tool(name, call["function"].get("arguments"))
                self.messages.append({"role": "tool", "tool_call_id": call_id, "content": text_out})
                pictures += [(name, img) for img in imgs]
            if pictures:
                parts = [{"type": "text", "text": "Images returned by: " + ", ".join(n for n, _ in pictures)}]
                parts += [{"type": "image_url", "image_url": {"url": f"data:{img.mime_type};base64,{img.data}"}}
                          for _, img in pictures]
                self.messages.append({"role": "user", "content": parts})
                self._drop_old_images()
        return f"[stopped after {self.max_steps} model turns without a final answer]"

    async def _run_tool(self, name: str, raw_args) -> tuple[str, list]:
        try:
            args = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
        except json.JSONDecodeError as e:
            self.log(f"  {name}: arguments are not valid JSON")
            return f"Error: the arguments are not valid JSON ({e}). Send them again as one JSON object.", []
        self.log(f"→ {name}({_short(args)})")
        try:
            res = await self.client.call_tool(name, args)
        except Exception as e:  # unknown tool, protocol error: tell the model, keep going
            return f"Error: {e}", []
        texts = [b.text for b in res.content if b.type == "text"]
        imgs = [b for b in res.content if b.type == "image"]
        out = "\n".join(texts)
        if res.is_error:
            out = "Error: " + out
        if imgs:
            out += (f"\n[{len(imgs)} image(s): see the next message]" if self.images
                    else f"\n[{len(imgs)} image(s) left out: this model receives no images]")
        return out, imgs if self.images else []

    def _drop_old_images(self):
        """Keep the newest keep_images images; replace older ones with a note."""
        seen = 0
        for m in reversed(self.messages):
            if m["role"] != "user" or not isinstance(m["content"], list):
                continue
            parts = []
            for p in m["content"]:
                if p["type"] == "image_url":
                    seen += 1
                    if seen > self.keep_images:
                        p = {"type": "text", "text": "[older image removed]"}
                parts.append(p)
            m["content"] = parts


def _short(args: dict) -> str:
    s = json.dumps(args, ensure_ascii=False)
    return s if len(s) <= 160 else s[:157] + "..."


async def run(a) -> int:
    llm = LLM(base_url=a.base_url, model=a.model, api_key=a.api_key, temperature=a.temperature, timeout=a.timeout)
    for noisy in ("httpx2", "httpcore2", "httpx", "httpcore"):  # one INFO line per request otherwise
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if a.mcp_url:
        target = a.mcp_url
    else:
        from .server import quiet_logging, server
        quiet_logging()
        target = server
    async with Client(target, read_timeout_seconds=max(600.0, a.timeout)) as client:
        agent = Agent(llm, client, images=not a.no_images, keep_images=a.keep_images, max_steps=a.max_steps,
                      inline=a.inline_refs)
        await agent.start()
        prompt = a.prompt
        while True:
            if not prompt:
                try:
                    prompt = input("\nyou> ").strip()
                except EOFError:
                    return 0
                if prompt in ("", "exit", "quit"):
                    return 0
            print(await agent.ask(prompt))
            if a.once:
                return 0
            prompt = None


def main(argv: list[str] | None = None):
    env = os.environ.get
    ap = argparse.ArgumentParser(prog="eisen-agent", description="Read drawings with any OpenAI-compatible LLM, local or hosted.")
    ap.add_argument("prompt", nargs="?", help="first message; without it the agent asks")
    ap.add_argument("--base-url", default=env("EISEN_LLM_BASE_URL", DEFAULT_BASE_URL),
                    help="chat-completions endpoint up to /v1 (default: $EISEN_LLM_BASE_URL or Ollama on localhost)")
    ap.add_argument("--model", default=env("EISEN_LLM_MODEL"), help="model name (default: $EISEN_LLM_MODEL)")
    ap.add_argument("--api-key", default=env("EISEN_LLM_API_KEY") or env("OPENAI_API_KEY"),
                    help="default: $EISEN_LLM_API_KEY or $OPENAI_API_KEY; local servers need none")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--mcp-url", help="use a running eisen server (eisen-mcp --http) instead of starting one in-process")
    ap.add_argument("--no-images", action="store_true", help="for models without vision: send no images")
    ap.add_argument("--inline-refs", action="store_true",
                    help="inline $ref in the tool schemas, for servers that reject $defs (makes them larger)")
    ap.add_argument("--keep-images", type=int, default=3, help="images kept in the conversation (default 3)")
    ap.add_argument("--max-steps", type=int, default=80, help="model turns per message (default 80)")
    ap.add_argument("--once", action="store_true", help="answer the first message and exit")
    ap.add_argument("--timeout", type=float, default=600.0,
                    help="seconds to wait for one model turn (default 600); slow local models may need more")
    a = ap.parse_args(argv)
    if not a.model:
        ap.error("give --model or set EISEN_LLM_MODEL (for example qwen3-vl:8b in Ollama)")
    try:
        sys.exit(asyncio.run(run(a)))
    except KeyboardInterrupt:
        sys.exit(130)
    except (RuntimeError, httpx2.HTTPError, BaseExceptionGroup) as e:
        msg = explain(e, a.base_url, a.timeout)
        if msg is None:
            raise
        print(f"eisen-agent: {msg}", file=sys.stderr)
        sys.exit(1)


def _leaves(exc: BaseException):
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            yield from _leaves(sub)
    else:
        yield exc


def explain(exc: BaseException, base_url: str, timeout: float) -> str | None:
    """A one-line message for the errors a user can act on; None for anything else (a bug: show the traceback).
    Errors raised inside the MCP client arrive wrapped in exception groups."""
    for e in _leaves(exc):
        if isinstance(e, httpx2.TimeoutException):
            return (f"the model did not answer within {timeout:g} s. A slow local model may need --timeout, "
                    "a smaller model, fewer images (--keep-images 1) or a GPU that holds the whole model.")
        if isinstance(e, httpx2.ConnectError):
            return f"can't reach {base_url}: is the model server running, and does the URL end in /v1?"
        if isinstance(e, (RuntimeError, httpx2.HTTPError)):
            return str(e)
    return None


if __name__ == "__main__":
    main()
