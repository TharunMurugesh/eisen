"""The public server's web pages: the home page (what Eisen is and how to connect to it) and a workspace.

Self-contained HTML: no external fonts, scripts or styles. Without JavaScript every connection guide is shown;
with it, the dropdown shows one at a time.
"""

from __future__ import annotations

import html
from pathlib import Path
from urllib.parse import quote

from starlette.responses import HTMLResponse

from .sheet import DRAWING_EXTENSIONS

REPO = "https://github.com/TharunMurugesh/eisen"
OUT_FOLDER = "eisen_out"

STYLE = """
:root{--bg:#f7f8fa;--card:#fff;--ink:#1b1f24;--muted:#5c6670;--line:#dde1e6;--accent:#1765c1;--accent-ink:#fff;--code:#f0f2f5;--warn:#fff6e0;--danger:#c92a2a}
@media (prefers-color-scheme:dark){:root{--bg:#101317;--card:#171b21;--ink:#e6e9ed;--muted:#9aa4af;--line:#2a3038;--accent:#5aa2f0;--accent-ink:#08121f;--code:#1f252d;--warn:#2c2616;--danger:#ff8787}}
*{box-sizing:border-box}
body{font:16px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;background:var(--bg);color:var(--ink)}
a{color:var(--accent)}
.wrap{max-width:60rem;margin:0 auto;padding:0 1.25rem}
header{border-bottom:1px solid var(--line);background:var(--card)}
header .wrap{display:flex;gap:1.25rem;align-items:center;flex-wrap:wrap;padding-top:.7rem;padding-bottom:.7rem}
.brand{font-weight:700;font-size:1.15rem;color:var(--ink);text-decoration:none;margin-right:auto}
header nav{display:flex;gap:.9rem;flex-wrap:wrap;font-size:.95rem}header nav a{text-decoration:none}
.hero{display:grid;grid-template-columns:1.2fr .8fr;gap:2rem;align-items:center;padding-top:3rem}
.hero svg{width:100%;height:auto;color:var(--accent)}
@media (max-width:44rem){.hero{grid-template-columns:1fr;padding-top:1.5rem}.hero svg{max-width:20rem}}
h1{font-size:2rem;line-height:1.2;margin:0 0 .8rem}h2{font-size:1.35rem;margin:3rem 0 1rem}h3{font-size:1.05rem;margin:0 0 .5rem}
.lead{font-size:1.1rem;color:var(--muted);margin-top:0}
.actions{display:flex;gap:.7rem;flex-wrap:wrap}.actions form{margin:0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(15rem,1fr));gap:1rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:1.1rem 1.25rem}
.card p{margin:.3rem 0}
.note{background:var(--warn);border:1px solid var(--line);border-radius:10px;padding:.8rem 1.1rem;margin:1rem 0}
code,pre,.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.88em;background:var(--code);border-radius:5px}
code{padding:.1rem .3rem;overflow-wrap:anywhere}
pre{padding:.8rem 1rem;margin:.6rem 0;white-space:pre-wrap;overflow-wrap:anywhere}
.copyable{position:relative}.copyable pre{padding-right:4.5rem}
.copy{position:absolute;top:.4rem;right:.4rem;font-size:.8rem;padding:.15rem .6rem}
button,.btn{font:inherit;padding:.5rem 1rem;border-radius:7px;border:1px solid var(--accent);background:var(--accent);color:var(--accent-ink);cursor:pointer;text-decoration:none;display:inline-block}
button.plain,.btn.plain{background:var(--card);color:var(--accent)}button.danger{background:var(--card);color:var(--danger);border-color:var(--danger)}
select{font:inherit;width:100%;max-width:28rem;padding:.55rem .7rem;border-radius:7px;border:1px solid var(--line);background:var(--card);color:var(--ink)}
label{display:block;font-weight:600;margin-bottom:.35rem}
.guide{margin-top:1rem}.guide ol{padding-left:1.25rem;margin:.4rem 0}.guide li{margin:.3rem 0}
table{width:100%;border-collapse:collapse;font-size:.95rem}td{padding:.45rem .5rem;border-bottom:1px solid var(--line);vertical-align:top}td:first-child{white-space:nowrap}
summary{cursor:pointer;font-weight:600}
.drop{border:2px dashed var(--line);background:var(--card);border-radius:10px;padding:1.5rem;text-align:center;margin:1rem 0}
.drop.on{border-color:var(--accent)}
ul{padding-left:1.2rem}li{margin:.25rem 0}.muted{color:var(--muted);font-size:.9rem}
textarea{width:100%;font:inherit;font-size:.9rem;padding:.6rem;border-radius:7px;border:1px solid var(--line);background:var(--card);color:var(--ink)}
footer{border-top:1px solid var(--line);margin-top:3.5rem;padding:1.5rem 0 2.5rem;color:var(--muted);font-size:.9rem}
"""

# a flat part with its dimensions, as a drawing would show it
_PLATE = """<svg viewBox="0 0 260 190" role="img" aria-label="A dimensioned flat plate with four holes">
<g fill="none" stroke="currentColor"><rect x="30" y="20" width="200" height="130" rx="10" stroke-width="2.5"/>
<g stroke-width="2"><circle cx="55" cy="45" r="9"/><circle cx="205" cy="45" r="9"/><circle cx="55" cy="125" r="9"/><circle cx="205" cy="125" r="9"/>
<rect x="95" y="72" width="70" height="26" rx="13"/></g>
<path stroke-width="1" d="M30 156v22M230 156v22M30 172h200M236 20h20M236 150h20M250 20v130"/></g>
<g fill="currentColor" font-size="12" font-family="ui-monospace,monospace"><text x="118" y="168">200</text><text x="0" y="0" transform="translate(246 96) rotate(-90)">130</text><text x="66" y="40">4×Ø18</text></g></svg>"""

_COPY_JS = """
for (const b of document.querySelectorAll('.copy')) b.onclick = () => {
  navigator.clipboard.writeText(b.parentNode.querySelector('pre').textContent).then(() => {
    b.textContent = 'Copied'; setTimeout(() => b.textContent = 'Copy', 1500); });
};"""


def page(title: str, body: str, script: str = "") -> HTMLResponse:
    doc = (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
           f"<meta name='robots' content='noindex'><title>{html.escape(title)}</title><style>{STYLE}</style></head><body>"
           f"<header><div class='wrap'><a class='brand' href='/'>Eisen</a><nav><a href='/#connect'>Connect</a><a href='/#how'>How it works</a>"
           f"<a href='/#tools'>Tools</a><a href='{REPO}'>Source on GitHub</a></nav></div></header>"
           f"<main class='wrap'>{body}</main>"
           f"<footer><div class='wrap'>Eisen is open source under the <a href='{REPO}/blob/master/LICENSE'>Apache-2.0 licence</a>. "
           f"<a href='{REPO}'>Source code</a> · <a href='{REPO}#readme'>README</a> · <a href='{REPO}/tree/master/docs'>Design documents</a> · "
           f"<a href='{REPO}/issues'>Report a problem</a></div></footer>"
           f"<script>{_COPY_JS}{script}</script></body></html>")
    return HTMLResponse(doc, headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


def _code(text: str) -> str:
    return f"<div class='copyable'><pre>{html.escape(text)}</pre><button type='button' class='copy plain'>Copy</button></div>"


def _steps(*items: str) -> str:
    return "<ol>" + "".join(f"<li>{i}</li>" for i in items) + "</ol>"


def guides(base: str) -> list[tuple[str, str, str, str]]:
    """(id, group, name, HTML) for every way of connecting a model to this server at `base`."""
    url = f"{base}/mcp"
    clone = f"git clone {REPO}\ncd eisen\nuv sync"
    needs_clone = (f"<p>Needs <a href='https://docs.astral.sh/uv/'>uv</a>. Get Eisen once:</p>{_code(clone)}")
    agent_note = (f"<p>Run this way, everything stays on your machine. To use this server's tools instead, add "
                  f"<code>--mcp-url {html.escape(url)}</code>; the drawings then have to be uploaded here.</p>")
    ask = '"Read samples/mounting_plate.pdf and export it to DXF"'
    hosted = "Apps that connect to this server"
    agent = "Models without an MCP app (eisen-agent)"
    own = "Run Eisen on your own computer"
    return [
        ("claude", hosted, "Claude: web, desktop app and phone",
         _steps("Open <b>Settings → Connectors</b> on claude.ai or in the desktop app.",
                "Choose <b>Add custom connector</b>, name it <code>eisen</code> and paste this address:" + _code(url),
                "Leave authentication empty and save. The connector also appears in the phone app.",
                "In a new chat, turn eisen on and ask: <i>“Make me an eisen workspace.”</i>")),
        ("claude-code", hosted, "Claude Code",
         _steps("Run this once:" + _code(f"claude mcp add --transport http --scope user eisen {url}"),
                "Start Claude Code; <code>/mcp</code> shows whether it is connected.")),
        ("cursor", hosted, "Cursor",
         _steps("Add this to <code>~/.cursor/mcp.json</code>:" + _code(f'{{\n  "mcpServers": {{\n    "eisen": {{ "url": "{url}" }}\n  }}\n}}'),
                "Turn eisen on under Cursor's MCP settings.")),
        ("vscode", hosted, "VS Code (GitHub Copilot, agent mode)",
         _steps("Add this to <code>.vscode/mcp.json</code>:" + _code(f'{{\n  "servers": {{\n    "eisen": {{ "type": "http", "url": "{url}" }}\n  }}\n}}'),
                "Start the server from that file, then use Copilot Chat in agent mode.")),
        ("gemini", hosted, "Gemini CLI",
         _steps("Add this to <code>~/.gemini/settings.json</code>:" + _code(f'{{\n  "mcpServers": {{\n    "eisen": {{ "httpUrl": "{url}" }}\n  }}\n}}'),
                "Restart Gemini CLI.")),
        ("codex", hosted, "Codex CLI",
         _steps("Add this to <code>~/.codex/config.toml</code>:" + _code(f'[mcp_servers.eisen]\nurl = "{url}"'),
                "Restart Codex.")),
        ("lmstudio", hosted, "LM Studio (local model)",
         _steps("Download a model that supports <b>tool use</b> and <b>vision</b>, and load it with a context of 32k tokens or more.",
                "Open <b>Program → Install → Edit mcp.json</b> and add:" + _code(f'{{\n  "mcpServers": {{\n    "eisen": {{ "url": "{url}" }}\n  }}\n}}'),
                "Turn the eisen tools on in the chat.")),
        ("openwebui", hosted, "Open WebUI",
         _steps("Open <b>Admin Settings → External Tools</b> and add a server of type <b>MCP (Streamable HTTP)</b>.",
                "Enter the address, with no authentication:" + _code(url),
                "Enable the tool in a chat with a model that supports tool calls.")),
        ("other", hosted, "Any other MCP client",
         "<p>Use the <b>Streamable HTTP</b> transport, with no authentication:</p>" + _code(url)),
        ("ollama", agent, "Ollama (local model)",
         needs_clone + "<p>Pull a model and give it room (Eisen needs 32k tokens of context):</p>"
         + _code("ollama pull qwen3-vl:8b\nOLLAMA_CONTEXT_LENGTH=32768 ollama serve") + "<p>Then, in another terminal:</p>"
         + _code(f"uv run eisen-agent --model qwen3-vl:8b {ask}") + agent_note),
        ("llamacpp", agent, "llama.cpp (local model)",
         needs_clone + _code("llama-server -m model.gguf --mmproj mmproj.gguf --jinja -c 32768 --port 8080")
         + _code(f"uv run eisen-agent --base-url http://localhost:8080/v1 --model local {ask}") + agent_note),
        ("vllm", agent, "vLLM (your GPU server)",
         needs_clone + _code("vllm serve Qwen/Qwen3-VL-8B-Instruct --enable-auto-tool-choice --tool-call-parser hermes --max-model-len 32768")
         + _code(f"uv run eisen-agent --base-url http://gpu-server:8000/v1 --model Qwen/Qwen3-VL-8B-Instruct {ask}") + agent_note),
        ("api", agent, "Hosted API with a key (OpenAI, OpenRouter, Gemini)",
         needs_clone + "<p>Set your key, then pick the provider's line:</p>" + _code("export EISEN_LLM_API_KEY=your-key")
         + _code(f"uv run eisen-agent --base-url https://api.openai.com/v1 --model <model> {ask}")
         + _code(f"uv run eisen-agent --base-url https://openrouter.ai/api/v1 --model <provider/model> {ask}")
         + _code(f"uv run eisen-agent --base-url https://generativelanguage.googleapis.com/v1beta/openai --model <gemini model> {ask}")),
        ("local", own, "Claude Desktop or another app, fully local",
         needs_clone + "<p>Add this to the app's MCP config (Claude Desktop: <b>Settings → Developer → Edit Config</b>), "
         "with the folder you cloned into:</p>"
         + _code('{\n  "mcpServers": {\n    "eisen": {\n      "command": "uv",\n      "args": ["run", "--quiet", "--directory", "/path/to/eisen", "eisen-mcp"]\n    }\n  }\n}')
         + f"<p>Eisen then reads drawings straight from your disk, with no uploads. "
           f"<a href='{REPO}#mcp-apps'>More in the README</a>, including Windows with WSL.</p>"),
    ]


_TOOLS = [
    ("new_workspace", "Start a workspace and get its upload link"),
    ("list_drawings", "List the drawings in a workspace"),
    ("open_drawing", "Sheet size, what is on it, unit and scale hints, an overview image"),
    ("view_region", "Zoom into part of the sheet"),
    ("get_text", "The exact printed text, with positions"),
    ("get_geometry", "The drawn lines and circles, with coordinates"),
    ("place_view", "Find a flat view from the outline's printed size"),
    ("check_part", "Check a reading against the printed values and the drawn geometry"),
    ("overlay_part", "Show the reading in red over the drawing"),
    ("export_dxf", "Write the DXF, the part description and a review report"),
    ("write_job_file", "A job list for nesting, grouped by material and thickness"),
]

_PICK_JS = """
const pick = document.getElementById('pick'), guides = document.querySelectorAll('.guide');
const show = () => guides.forEach(g => g.hidden = g.id !== 'guide-' + pick.value);
const asked = location.hash.replace('#connect-', '');
if (document.getElementById('guide-' + asked)) pick.value = asked;
pick.onchange = () => { show(); history.replaceState(null, '', '#connect-' + pick.value); };
document.getElementById('picker').hidden = false; show();
if (asked && asked !== location.hash) document.getElementById('connect').scrollIntoView();"""


def home(base: str, keep_days: float) -> HTMLResponse:
    all_guides = guides(base)
    options = ""
    for group in dict.fromkeys(g[1] for g in all_guides):
        inner = "".join(f"<option value='{i}'>{html.escape(n)}</option>" for i, gr, n, _ in all_guides if gr == group)
        options += f"<optgroup label='{html.escape(group)}'>{inner}</optgroup>"
    panels = "".join(f"<div class='guide card' id='guide-{i}'><h3>{html.escape(n)}</h3>{body}</div>" for i, _, n, body in all_guides)
    tools = "".join(f"<tr><td><code>{n}</code></td><td>{html.escape(d)}</td></tr>" for n, d in _TOOLS)
    return page("Eisen: sheet metal drawings to DXF, over MCP", f"""
<section class="hero"><div>
<h1>Sheet metal drawings to nesting-ready DXF</h1>
<p class="lead">Eisen is an MCP server. Your AI model reads the drawing; Eisen measures it, checks every value
and writes the files. A person approves each part before it is cut.</p>
<div class="actions"><a class="btn" href="#connect">Connect your model</a>
<form method="post" action="/w"><button class="plain">Upload drawings</button></form>
<a class="btn plain" href="{REPO}">Source code</a></div>
</div>{_PLATE}</section>

<h2 id="how">How it works</h2>
<div class="cards">
<div class="card"><h3>1. Upload</h3><p>Ask your assistant for a workspace, or press <b>Upload drawings</b>. PDFs and images work, from a computer or a phone.</p></div>
<div class="card"><h3>2. Read and check</h3><p>The model writes down the part with evidence for every value. Eisen checks it against the printed text and the drawn lines, and blocks what doesn't match.</p></div>
<div class="card"><h3>3. Download</h3><p>A DXF that has been read back and verified, the part as JSON, a review report, and a job list grouped by material and thickness.</p></div>
</div>
<p class="muted">Handles flat parts: circles, slots, rectangles, hole patterns and line-and-arc profiles, in millimetres or inches. Bends and unfolding are not handled.</p>

<h2 id="connect">Connect your model</h2>
<div id="picker" hidden><label for="pick">What are you connecting?</label><select id="pick">{options}</select></div>
{panels}
<p class="muted">The model must support tool calls, and to read drawings it should also accept images.</p>

<h2 id="tools">Tools the model gets</h2>
<div class="card"><details><summary>Show all {len(_TOOLS)} tools</summary><table>{tools}</table></details></div>

<h2>Before you upload</h2>
<div class="note">
<p>This is a public server with no accounts. Anyone with a workspace's link can open it, and your drawing is sent to this server and to your model's provider. Upload only drawings you are allowed to share.</p>
<p>Files are kept for up to {keep_days:g} days after their last use, and can disappear sooner when the server sleeps or restarts, so download your exports right away. The first request after a quiet spell takes about a minute.</p>
</div>""", _PICK_JS)


def workspace(ws: str, d: Path, base: str, keep_days: float, max_file_mb: float) -> HTMLResponse:
    drawings = sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in DRAWING_EXTENSIONS)
    out = d / OUT_FOLDER
    outputs = sorted(p for p in out.iterdir() if p.is_file()) if out.is_dir() else []
    tell = f"My drawings are in eisen workspace {ws}" + (": " + ", ".join(f"{ws}/{p.name}" for p in drawings) if drawings else "")
    files = "".join(f"<li><a href='/files/{quote(ws)}/{quote(p.name)}'>{html.escape(p.name)}</a> "
                    f"<span class='muted'>{p.stat().st_size / 1e6:.1f} MB</span></li>" for p in drawings) or "<li class='muted'>None yet</li>"
    made = "".join(f"<li><a href='/files/{quote(ws)}/{OUT_FOLDER}/{quote(p.name)}' download>{html.escape(p.name)}</a></li>"
                   for p in outputs) or "<li class='muted'>Nothing exported yet</li>"
    upload_js = f"""
const max={max_file_mb:g}*1e6, st=document.getElementById('status'), drop=document.getElementById('drop');
async function send(files){{
  for (const f of files){{
    if (f.size>max){{st.textContent=f.name+' is over {max_file_mb:g} MB';continue;}}
    st.textContent='Uploading '+f.name+'…';
    const r=await fetch('/w/{ws}/files/'+encodeURIComponent(f.name),{{method:'PUT',body:f}});
    if(!r.ok){{st.textContent=f.name+': '+await r.text();return;}}
  }}
  location.reload();
}}
document.getElementById('pick').onchange=e=>send(e.target.files);
drop.ondragover=e=>{{e.preventDefault();drop.classList.add('on')}};
drop.ondragleave=()=>drop.classList.remove('on');
drop.ondrop=e=>{{e.preventDefault();drop.classList.remove('on');send(e.dataTransfer.files)}};"""
    return page(f"Eisen workspace {ws[:6]}…", f"""
<h2>Your workspace</h2>
<p class="muted">Bookmark this page: it is the only way back to these files. They are kept for up to {keep_days:g} days after their last use,
and can disappear sooner if the server sleeps or restarts.</p>
<div class="drop" id="drop"><p>Drop PDFs or images here</p>
<input type="file" id="pick" multiple accept="{','.join(sorted(DRAWING_EXTENSIONS))}"><p id="status" class="muted"></p></div>
<div class="cards">
<div class="card"><h3>Drawings</h3><ul>{files}</ul></div>
<div class="card"><h3>Exported files</h3><ul>{made}</ul><button class="plain" onclick="location.reload()">Refresh</button></div>
</div>
<h2>Tell your assistant</h2>
<div class="copyable"><pre>{html.escape(tell)}</pre><button type="button" class="copy plain">Copy</button></div>
<p class="muted">Not connected yet? <a href="/#connect">Set up your model</a> with <code>{html.escape(base)}/mcp</code>.</p>
<form method="post" action="/w/{ws}/delete" onsubmit="return confirm('Delete this workspace and every file in it?')">
<button class="danger">Delete workspace</button></form>""", upload_js)
