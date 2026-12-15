"""The download view a hosted server shows in the chat under export_dxf and write_job_file (an MCP App).

claude.ai and other MCP App hosts render it in a sandboxed frame. It reads the tool result's download links and
saves each file with the host's downloadFile, which puts a real download in the chat. The files' text comes in the
result itself, under _meta (FILES_META): by the time the user clicks, the server may have slept and lost them. A file
too large to come along is fetched through the app-only tool read_export. Hosts without downloads get the links
to open instead.

The ext-apps library the view runs on is vendored (vendor/ext-apps) and inlined: the view needs no CDN.
"""

import re
from pathlib import Path

URI = "ui://eisen/downloads.html"
FILES_META = "eisen/files"           # in a result's _meta: {download link: file text}

_EXT_APPS = Path(__file__).parent / "vendor" / "ext-apps" / "app-with-deps.js"


def _ext_apps() -> str:
    """The vendored ext-apps bundle as a statement for the view's inline module: `const App = ...`. The bundle runs
    in a function of its own, so its minified names can't clash with the view's, and its closing export list
    becomes that function's return value."""
    js = _EXT_APPS.read_text(encoding="utf-8")
    m = re.search(r"export\s*\{([^}]*)\}\s*;?\s*$", js)
    if not m:
        raise RuntimeError(f"{_EXT_APPS}: no export list at the end; the bundle's shape changed")
    exports = {}
    for item in m.group(1).split(","):
        local, _, public = item.strip().partition(" as ")
        exports[public or local] = local
    if "</script" in js.lower() or "<!--" in js:
        raise RuntimeError(f"{_EXT_APPS}: holds text that would end an inline script")
    return f"const App = (() => {{\n{js[:m.start()]}\nreturn {exports['App']};\n}})();\n"

HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{color-scheme:light dark;--ink:#1b1f24;--muted:#5c6670;--line:#dde1e6;--accent:#1765c1;--accent-ink:#fff;--bg:transparent;--ok:#2b8a3e;--bad:#c92a2a;--warn:#a05a00}
@media (prefers-color-scheme:dark){:root{--ink:#e6e9ed;--muted:#9aa4af;--line:#2f353d;--accent:#5aa2f0;--accent-ink:#08121f;--ok:#69db7c;--bad:#ff8787;--warn:#ffc078}}
body{font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;padding:12px 14px;color:var(--ink);background:var(--bg)}
h1{font-size:15px;margin:0 0 8px;display:flex;gap:8px;align-items:center}
.tag{font-size:12px;font-weight:600;padding:1px 8px;border-radius:99px;border:1px solid currentColor}
.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}.muted{color:var(--muted)}
ul{list-style:none;padding:0;margin:0 0 10px}
li{display:flex;align-items:center;gap:10px;padding:7px 0;border-top:1px solid var(--line)}
li:first-child{border-top:0}
.name{flex:1;min-width:0;overflow-wrap:anywhere}.kind{color:var(--muted);font-size:12px}
button{font:inherit;padding:5px 12px;border-radius:6px;border:1px solid var(--accent);background:transparent;color:var(--accent);cursor:pointer;white-space:nowrap}
button.primary{background:var(--accent);color:var(--accent-ink)}
button:disabled{opacity:.6;cursor:default}
#status{min-height:1.2em;margin:6px 0 0}
</style></head>
<body><div id="root"><p class="muted">Preparing the files…</p></div><p id="status" class="muted"></p>
<script type="module">
__EXT_APPS__
const app = new App({ name: "Eisen downloads", version: "1.0.0" });
const root = document.getElementById("root"), status = document.getElementById("status");
const KIND = { dxf: ["DXF for nesting", "application/dxf"], json: ["Part description", "application/json"],
               md: ["Review report", "text/markdown"], csv: ["Nesting job list", "text/csv"] };
const esc = s => String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const nameOf = url => decodeURIComponent(url.split("/").pop());
let embedded = {};
const kindOf = name => KIND[name.split(".").pop().toLowerCase()] || ["File", "text/plain"];

function collect(obj, out) {
  if (!obj || typeof obj !== "object") return out;
  if (obj.downloads && typeof obj.downloads === "object") for (const u of Object.values(obj.downloads)) out.add(u);
  for (const [k, v] of Object.entries(obj)) if (k !== "downloads") collect(v, out);
  return out;
}

async function fileOf(url) {
  const name = nameOf(url);
  let text = embedded[url];
  if (typeof text !== "string") {        // too large to come with the result: ask the server
    const r = await app.callServerTool({ name: "read_export", arguments: { path: url } });
    text = (r.content || []).find(c => c.type === "text")?.text ?? "";
    if (r.isError) throw new Error(text || "the server couldn't read " + name);
  }
  return { type: "resource", resource: { uri: "file:///" + name, mimeType: kindOf(name)[1], text } };
}

let busy = false;
async function save(urls, button) {
  if (busy) return;
  busy = true; button.disabled = true; status.className = "muted"; status.textContent = "Getting the files…";
  try {
    const contents = [];
    for (const u of urls) contents.push(await fileOf(u));
    const { isError } = await app.downloadFile({ contents }, { timeout: 600000 });
    status.textContent = isError ? "The download didn't finish." : "Downloaded.";
  } catch (e) {
    status.className = "bad"; status.textContent = "Download failed: " + (e && e.message ? e.message : e) +
      " Files are lost when the server sleeps or restarts: ask for the export again.";
  }
  busy = false; button.disabled = false;
}

function show(result) {
  embedded = (result._meta || {})["__FILES_META__"] || {};
  const text = (result.content || []).find(c => c.type === "text")?.text;
  let data = null;
  try { data = JSON.parse(text); } catch { }
  const urls = [...collect(data, new Set())];
  if (!urls.length) {
    const blocked = data && (data.exported === false || (data.items || []).some(i => i.exported === false));
    root.innerHTML = blocked
      ? '<h1>Not exported <span class="tag bad">blocked</span></h1><p class="muted">The check found problems that stop the export. The assistant will fix them and export again.</p>'
      : '<p class="muted">No files to download.</p>';
    return;
  }
  const canSave = !!app.getHostCapabilities()?.downloadFile;
  const verified = data && (data.dxf_verified === true || (data.items || []).every(i => i.dxf_verified !== false));
  const parts = data ? (data.items || [data]) : [];
  const unchecked = parts.some(i => i.checked_against_drawing === false);
  const review = data ? (data.to_review || []).length + (data.items || []).reduce((n, i) => n + (i.to_review || []).length, 0) : 0;
  root.innerHTML =
    `<h1>Eisen export ${data && "rows" in data ? "" : verified ? '<span class="tag ok">DXF verified</span>' : '<span class="tag bad">DXF not verified</span>'}` +
    `${unchecked ? ' <span class="tag warn">not checked against the drawing</span>' : ""}</h1>` +
    "<ul>" + urls.map((u, i) => { const n = nameOf(u), [k] = kindOf(n);
      return `<li><span class="name">${esc(n)}<br><span class="kind">${esc(k)}</span></span><button data-i="${i}">${canSave ? "Download" : "Open"}</button></li>`; }).join("") + "</ul>" +
    (canSave && urls.length > 1 ? '<button class="primary" id="all">Download all</button> ' : "") +
    (review ? `<span class="muted">${review} item(s) for a person to review before cutting: see the report.</span>` : "");
  for (const b of root.querySelectorAll("li button")) {
    const u = urls[+b.dataset.i];
    b.onclick = () => canSave ? save([u], b) : app.openLink({ url: u });
  }
  const all = document.getElementById("all");
  if (all) all.onclick = () => save(urls, all);
}

app.ontoolresult = show;
await app.connect();
</script></body></html>
""".replace("__FILES_META__", FILES_META).replace("__EXT_APPS__", _ext_apps())
