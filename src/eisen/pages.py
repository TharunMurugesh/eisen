"""The public server's web pages: the home page (what Eisen is and how to connect to it) and a workspace.

Self-contained HTML: no external fonts, scripts or styles. The fonts (Kerf and Kerf Mono, SIL Open Font License) and
the icon come from Eisen itself, out of assets/. The look borrows from a technical drawing: a faint grid, monospace
labels like dimension text, one teal accent. Without JavaScript every connection guide is shown; with it,
the dropdown shows one at a time.

Each page's Content-Security-Policy allows only its own stylesheet and script, by their SHA-256 hashes: no inline
style or event-handler attributes, no other origin. A string that ever slipped through the escaping into a page could
then add markup, but not run script.
"""

from __future__ import annotations

import base64
import hashlib
import html
from pathlib import Path
from urllib.parse import quote

from starlette.responses import HTMLResponse

from .sheet import DRAWING_EXTENSIONS

REPO = "https://github.com/TharunMurugesh/eisen"
OUT_FOLDER = "eisen_out"

# Files the pages load from Eisen itself, served at /assets/<name> (hosted.py). Name -> media type; nothing else is served.
ASSETS_DIR = Path(__file__).parent / "assets"
ASSETS = {"kerf.woff2": "font/woff2", "kerf-italic.woff2": "font/woff2", "kerf-mono.woff2": "font/woff2",
          "favicon.svg": "image/svg+xml"}
ASSETS_VERSION = "1"  # bump when a file in assets/ changes: browsers keep each copy for a year


def asset_url(name: str) -> str:
    return f"/assets/{name}?v={ASSETS_VERSION}"


# The mark: a ring around an E-like cut. currentColor, so it takes the accent in light and dark.
LOGO = ("<svg viewBox='0 0 114 114' fill='currentColor' aria-hidden='true'>"
        "<path fill-rule='evenodd' d='M16 0H98A16 16 0 0 1 114 16V98A16 16 0 0 1 98 114H16A16 16 0 0 1 0 98V16A16 16 0 0 1 16 0Z"
        "M16 12A4 4 0 0 0 12 16V98A4 4 0 0 0 16 102H98A4 4 0 0 0 102 98V16A4 4 0 0 0 98 12Z'/>"
        "<path d='M24 24H90L36 78H90V90H24Z'/></svg>")

FONT_FACES = "".join(
    f"@font-face{{font-family:{family};src:url('{asset_url(file)}') format('woff2');font-weight:{weights};"
    f"font-style:{style};font-display:swap}}\n"
    for family, file, weights, style in [
        ("Kerf", "kerf.woff2", "100 900", "normal"),
        ("Kerf", "kerf-italic.woff2", "100 900", "italic"),
        ("'Kerf Mono'", "kerf-mono.woff2", "300 700", "normal"),
    ])

STYLE = FONT_FACES + """
:root{--bg:#fbfbfa;--card:#fff;--ink:#16191d;--soft:#3d434a;--muted:#6a7179;--line:#e3e5e8;--accent:#0f766e;--accent-ink:#fff;
--grid:rgba(15,118,110,.07);--code:#f1f3f2;--shadow:0 1px 2px rgba(16,24,40,.04),0 6px 20px rgba(16,24,40,.05);--danger:#b42318}
@media (prefers-color-scheme:dark){:root{--bg:#0e1113;--card:#151a1d;--ink:#e8ecee;--soft:#c3cace;--muted:#8b949a;--line:#252c31;
--accent:#2dd4bf;--accent-ink:#06201d;--grid:rgba(45,212,191,.06);--code:#1b2226;--shadow:none;--danger:#ff8a80}}
*{box-sizing:border-box}
html{scroll-behavior:smooth;scroll-padding-top:5rem}
body{font:16px/1.7 "Kerf",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;margin:0;color:var(--ink);background:var(--bg)}
a{color:var(--accent);text-underline-offset:3px}
.wrap{max-width:60rem;margin:0 auto;padding:0 1.25rem}
header{position:sticky;top:0;z-index:5;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
header .wrap>div{display:flex;align-items:center;gap:1.5rem;height:3.6rem}
.brand{font:600 .95rem/1 "Kerf Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;letter-spacing:.08em;text-transform:uppercase;color:var(--ink);text-decoration:none;margin-right:auto;display:flex;align-items:center;gap:.55rem}
.brand svg{width:1.15rem;height:1.15rem;color:var(--accent);flex:none}
header nav{display:flex;gap:1.4rem;font-size:.9rem}header nav a{text-decoration:none;color:var(--soft)}header nav a:hover{color:var(--accent)}
.gh{font-size:.85rem;text-decoration:none;color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:.35rem .75rem}
@media (max-width:44rem){header nav{display:none}}
h1,h2,h3{color:var(--ink);font-weight:700}
h1{font-size:clamp(2.3rem,6vw,3.8rem);line-height:1.08;letter-spacing:-.035em;margin:1rem 0 1.3rem}
h1 .accent{color:var(--accent)}
h2{font-size:clamp(1.55rem,3.2vw,2rem);line-height:1.2;letter-spacing:-.025em;margin:.5rem 0 1.1rem}
h3{font-size:1.05rem;margin:0 0 .5rem}
.eyebrow{font:500 .75rem/1 "Kerf Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;letter-spacing:.12em;text-transform:uppercase;color:var(--accent);display:flex;align-items:center;gap:.6rem}
.eyebrow:after{content:"";flex:0 0 3rem;height:1px;background:currentColor;opacity:.5}
.hero{padding:4rem 0 3.5rem;position:relative}
.hero:before{content:"";position:absolute;top:0;bottom:0;left:calc(50% - 50vw);width:100vw;z-index:-1;background-image:linear-gradient(var(--grid) 1px,transparent 1px),linear-gradient(90deg,var(--grid) 1px,transparent 1px);
background-size:28px 28px;mask-image:linear-gradient(to bottom,#000 40%,transparent)}
.lead{font-size:1.12rem;color:var(--soft);max-width:38rem;margin:0 0 1.8rem}
p,li{color:var(--soft)}b,strong{color:var(--ink)}
section{border-top:1px solid var(--line);padding:3rem 0 1rem}
section>p,section>ul,section>ol{max-width:44rem}
.actions{display:flex;gap:1.3rem;align-items:center;flex-wrap:wrap}.actions form{margin:0}
.btn,button{font:500 .92rem/1 "Kerf",system-ui,-apple-system,"Segoe UI",sans-serif;padding:.8rem 1.15rem;border-radius:8px;border:1px solid var(--accent);
background:var(--accent);color:var(--accent-ink);cursor:pointer;text-decoration:none;display:inline-block}
.btn.plain,button.plain{background:var(--card);color:var(--ink);border-color:var(--line)}
.link{font-weight:500;text-decoration:none}.link:hover{text-decoration:underline}
button.danger{background:transparent;color:var(--danger);border-color:var(--danger)}
.hero.compact{padding-bottom:1rem}.hero.compact h1{font-size:clamp(2rem,5vw,2.8rem)}h3.spaced{margin-top:2.2rem}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(15rem,1fr));gap:1rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:1.25rem 1.4rem;box-shadow:var(--shadow)}
.card p{margin:.3rem 0}
code,pre{font-family:"Kerf Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.85em;background:var(--code);border-radius:6px;color:var(--ink)}
code{padding:.12rem .35rem;overflow-wrap:anywhere}
pre{padding:.85rem 1rem;margin:.6rem 0;white-space:pre-wrap;overflow-wrap:anywhere}
.copyable{position:relative}.copyable pre{padding-right:4.8rem}
.copy{position:absolute;top:.45rem;right:.45rem;font-size:.78rem;padding:.35rem .7rem;border-radius:6px}
select{font:inherit;width:100%;max-width:28rem;padding:.65rem .85rem;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--ink)}
label{display:block;font-weight:600;color:var(--ink);margin-bottom:.45rem}
.guide{margin-top:1rem}.guide ol{padding-left:1.25rem;margin:.4rem 0}.guide li{margin:.35rem 0}
.rows{list-style:none;padding:0;margin:0;max-width:none;counter-reset:plan}
.rows li{display:grid;grid-template-columns:2.5rem 12rem 1fr;gap:1.2rem;padding:1.05rem 0;border-bottom:1px solid var(--line);counter-increment:plan}
.rows li:before{content:counter(plan,decimal-leading-zero);font:500 .85rem/1.9 "Kerf Mono",ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--accent)}
.rows li:first-child{border-top:1px solid var(--line)}
@media (max-width:40rem){.rows li{grid-template-columns:2rem 1fr;gap:.2rem .8rem}.rows li span{grid-column:2}}
.drop{border:1.5px dashed var(--line);background:var(--card);border-radius:10px;padding:1.6rem;text-align:center;margin:1rem 0}
.drop.on{border-color:var(--accent)}
ul{padding-left:1.2rem}li{margin:.3rem 0}.muted{color:var(--muted);font-size:.9rem}
textarea{width:100%;font:inherit;padding:.6rem;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--ink)}
footer{border-top:1px solid var(--line);margin-top:3rem;padding:1.5rem 0 2.5rem;font-size:.88rem;color:var(--muted)}
footer .wrap{display:flex;justify-content:space-between;gap:1rem;flex-wrap:wrap}footer a{color:var(--soft)}
"""

_COPY_JS = """
for (const b of document.querySelectorAll('.copy')) b.onclick = () => {
  navigator.clipboard.writeText(b.parentNode.querySelector('pre').textContent).then(() => {
    b.textContent = 'Copied'; setTimeout(() => b.textContent = 'Copy', 1500); });
};"""


def _sha256(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def page(title: str, body: str, script: str = "") -> HTMLResponse:
    js = _COPY_JS + script
    doc = (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
           f"<meta name='robots' content='noindex'><title>{html.escape(title)}</title>"
           f"<link rel='icon' href='{asset_url('favicon.svg')}' type='image/svg+xml'>"
           f"<link rel='preload' href='{asset_url('kerf.woff2')}' as='font' type='font/woff2' crossorigin>"
           f"<style>{STYLE}</style></head><body>"
           f"<header><div class='wrap'><div><a class='brand' href='/'>{LOGO}Eisen</a>"
           f"<nav><a href='/#what'>What it is</a><a href='/#why'>Why</a><a href='/#setup'>Set up</a><a href='/#plans'>Plans</a></nav>"
           f"<a class='gh' href='{REPO}'>GitHub ↗</a></div></div></header>"
           f"<main class='wrap'>{body}</main>"
           f"<footer><div class='wrap'><span>Eisen is open source, "
           f"<a href='{REPO}/blob/master/LICENSE'>Apache-2.0</a>.</span>"
           f"<span><a href='{REPO}'>Source</a> · <a href='{REPO}#readme'>README</a> · <a href='{REPO}/tree/master/docs'>Design docs</a> · "
           f"<a href='{REPO}/issues'>Report a problem</a></span></div></footer>"
           f"<script>{js}</script></body></html>")
    csp = (f"default-src 'none'; script-src {_sha256(js)}; style-src {_sha256(STYLE)}; img-src 'self'; font-src 'self'; connect-src 'self'; "
           "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    return HTMLResponse(doc, headers={"Content-Security-Policy": csp, "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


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
                "In a new chat, turn eisen on, attach a drawing and ask: <i>“Make a DXF of this for nesting with eisen.”</i> "
                "The files come back in the chat with download buttons.")),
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


_PICK_JS = """
const pick = document.getElementById('pick'), guides = document.querySelectorAll('.guide');
const show = () => guides.forEach(g => g.hidden = g.id !== 'guide-' + pick.value);
const asked = location.hash.replace('#connect-', '');
if (document.getElementById('guide-' + asked)) pick.value = asked;
pick.onchange = () => { show(); history.replaceState(null, '', '#connect-' + pick.value); };
document.getElementById('picker').hidden = false; show();
if (asked && asked !== location.hash) document.getElementById('setup').scrollIntoView();"""


_PLANS = [
    ("Measured on real drawings", "A set of real customer drawings with approved DXFs, to measure each model's error rate "
     "before it is used in production, and an import test with nesting software."),
    ("Review and approval", "A record of who approved each part and when, and every correction a person makes, kept as "
     "data to improve the reading. An installer for people who don't use a terminal."),
    ("More inputs", "Customer DXF files, and DWG converted to DXF first. Reading text that a CAD export has turned into "
     "line strokes, so printed values on such drawings can be checked too."),
    ("Formed parts", "Unfolding parts drawn with bends into a flat pattern, with bend lines on their own layer."),
    ("A trained reader", "A model trained on the approved drawings, offered beside general LLMs behind the same tools, "
     "if it reads them better."),
]


def home(base: str, keep_days: float) -> HTMLResponse:
    all_guides = guides(base)
    options = ""
    for group in dict.fromkeys(g[1] for g in all_guides):
        inner = "".join(f"<option value='{i}'>{html.escape(n)}</option>" for i, gr, n, _ in all_guides if gr == group)
        options += f"<optgroup label='{html.escape(group)}'>{inner}</optgroup>"
    panels = "".join(f"<div class='guide card' id='guide-{i}'><h3>{html.escape(n)}</h3>{body}</div>" for i, _, n, body in all_guides)
    plans = "".join(f"<li><b>{html.escape(t)}</b><span>{html.escape(d)}</span></li>" for t, d in _PLANS)
    return page("Eisen: sheet metal drawings to DXF", f"""
<div class="hero">
<p class="eyebrow">MCP server · open source</p>
<h1>Sheet metal drawings in.<br><span class="accent">Verified DXF out.</span></h1>
<p class="lead">Eisen lets an AI model read a sheet metal drawing and turn it into a verified DXF, checking every
value against the drawing before anything is written.</p>
<div class="actions"><a class="btn" href="#setup">Set it up ↓</a><a class="link" href="{REPO}">Source on GitHub ↗</a></div>
</div>

<section id="what">
<p class="eyebrow">What it is</p>
<h2>A reader you can check.</h2>
<p>Eisen is an <a href="https://modelcontextprotocol.io">MCP</a> server: a set of tools an AI model uses to read a
sheet metal drawing (a PDF, or an image such as a scan or screenshot) and turn its flat part into a DXF file that
AutoCAD and nesting software import directly.</p>
<p>The model does the reading. Eisen gives it the drawing's exact text and line geometry, and zoomed images. The
model writes the part down as a description in which every value says where it came from: a printed dimension, a
calculation from printed numbers, a stated assumption, or a measurement. Eisen then checks that description against
the printed text and the drawn lines. Anything that doesn't match blocks the export. What passes becomes:</p>
<ul>
<li>a DXF per part (AutoCAD 2000, millimetres or inches), read back and verified after writing;</li>
<li>the part description as JSON;</li>
<li>a review report listing every value with its source, and what a person should look at;</li>
<li>a job list for a batch, grouped by material and thickness.</li>
</ul>
<p>It handles flat parts: outlines, round holes, slots, rectangular cutouts, rows and grids of holes, and profiles
of lines and arcs. Bends and unfolding are not handled yet. A person approves every part before it is cut.</p>
</section>

<section id="why">
<p class="eyebrow">Why it exists</p>
<h2>Models read. Geometry decides.</h2>
<p>Fabrication shops receive customer drawings as PDFs and print-outs. Before a part can be cut, someone redraws
its flat pattern in CAD for the nesting software, by hand, one part at a time. It is slow, and a mistyped
dimension becomes scrapped material.</p>
<p>Language models can now read drawings, but they can't be trusted on their own: they misread values and miss
holes, and do it confidently. So in Eisen the model never has the last word: every value is checked, and a DXF
exists only when nothing blocks.</p>
<p>The model is a choice, not a dependency. Claude or another hosted model gives the best reading. A local model
keeps the drawings on your own machine. Eisen is open source, so a shop can run all of it itself.</p>
</section>

<section id="setup">
<p class="eyebrow">Setting it up</p>
<h2>Connect your model.</h2>
<p>This server's address is <code>{html.escape(base)}/mcp</code>. Pick what you use:</p>
<div id="picker" hidden><label for="pick">What are you connecting?</label><select id="pick">{options}</select></div>
{panels}
<p class="muted">The model must support tool calls, and to read drawings it should also accept images.
This public server has no accounts. Drawings you send to it are kept for at most {keep_days:g} days, often less
because the server restarts, and the model's provider sees them too. Use it only for drawings you may share, or run
Eisen yourself.</p>
</section>

<section id="plans">
<p class="eyebrow">Expansion plans</p>
<h2>What comes next.</h2>
<ul class="rows">{plans}</ul>
<p class="muted">The design documents describe each step: <a href="{REPO}/tree/master/docs">docs on GitHub ↗</a></p>
</section>
""", _PICK_JS)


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
drop.ondrop=e=>{{e.preventDefault();drop.classList.remove('on');send(e.dataTransfer.files)}};
document.getElementById('refresh').onclick=()=>location.reload();
document.getElementById('delete').onsubmit=e=>{{if(!confirm('Delete this workspace and every file in it?'))e.preventDefault()}};"""
    return page(f"Eisen workspace {ws[:6]}…", f"""
<div class='hero compact'><p class='eyebrow'>Workspace</p><h1>Your drawings</h1></div>
<p class="muted">Bookmark this page: it is the only way back to these files. They are kept for up to {keep_days:g} days after their last use,
and can disappear sooner if the server sleeps, restarts or runs short of space.</p>
<div class="drop" id="drop"><p>Drop PDFs or images here</p>
<input type="file" id="pick" multiple accept="{','.join(sorted(DRAWING_EXTENSIONS))}"><p id="status" class="muted"></p></div>
<div class="cards">
<div class="card"><h3>Drawings</h3><ul>{files}</ul></div>
<div class="card"><h3>Exported files</h3><ul>{made}</ul><button type="button" class="plain" id="refresh">Refresh</button></div>
</div>
<h3 class="spaced">Tell your assistant</h3>
<div class="copyable"><pre>{html.escape(tell)}</pre><button type="button" class="copy plain">Copy</button></div>
<p class="muted">Not connected yet? <a href="/#connect">Set up your model</a> with <code>{html.escape(base)}/mcp</code>.</p>
<form method="post" action="/w/{ws}/delete" id="delete">
<button class="danger">Delete workspace</button></form>""", upload_js)
