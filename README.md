# Eisen

Eisen turns sheet metal drawings (PDF, or images such as scans and screenshots) into DXF files that
AutoCAD and nesting software can import directly. Between the drawing and the DXF sits a JSON part
description (the MDF format), in which every value records where it came from.

An LLM does the reading, through an MCP server: Claude, another hosted model, or a local model on
your own machine. Eisen supplies the tools the model reads with, and then checks the reading against
the drawing before it writes anything:

```
drawing ──► an LLM reads it with Eisen's tools ──► part JSON ──► checks ──► DXF + report
              (text with ids, exact geometry,                     │
               zoomed images)                                     └─ blocking problem: no DXF
```

A person approves each part before it is cut. The report lists what they need to look at.

## Install

Eisen needs Python 3.12 and [uv](https://docs.astral.sh/uv/). uv installs Python itself if needed.

```sh
# 1. uv (once per machine)
curl -LsSf https://astral.sh/uv/install.sh | sh                                   # Linux, macOS, WSL
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex" # Windows

# 2. Eisen: in the folder that holds this README
uv sync                 # create .venv and install Eisen with its dependencies
uv run pytest           # optional: run the tests

# 3. Check that it runs, without any model
uv run eisen open samples/mounting_plate.pdf --out out/
```

Eisen now has three commands: `eisen` (command line), `eisen-mcp` (the tool server for models) and
`eisen-agent` (connects models that have no MCP client). The paths below use `/path/to/eisen` for
this folder; replace it with yours.

## Choose a setup

| You want to use | Setup | Drawings leave the machine? |
|---|---|---|
| Claude in the terminal or VS Code | [Claude Code](#claude-code) | Yes, to Anthropic |
| Claude as a desktop app | [Claude Desktop](#claude-desktop) | Yes, to Anthropic |
| The model in Cursor, VS Code Copilot, Gemini CLI or Codex CLI | [Other MCP apps](#cursor-vs-code-gemini-cli-codex-cli) | Yes, to that app's provider |
| A local model in a desktop app | [LM Studio](#lm-studio) | No |
| A local model in a chat web page | [Open WebUI](#open-webui) | Not with a local model |
| A local model from the terminal | [Ollama](#ollama), [llama.cpp](#llamacpp), [vLLM](#vllm) with `eisen-agent` | No |
| A hosted API with a key (OpenAI, OpenRouter, Gemini, …) | [Hosted APIs](#hosted-apis-openai-openrouter-gemini) with `eisen-agent` | Yes, to that provider |
| Claude on the web or the phone, or one server for everyone | [A public server](#a-public-server) | Yes, to the server and the app's provider |

Whatever the setup, the model must support **tool calls**, and to read drawings it should also
accept **images**. A model without images can work only from the text layer and the vector
geometry of a PDF; it can't read scans. See [Choosing a model](#choosing-a-model).

Then ask, in any of them: "Read samples/mounting_plate.pdf and export it to DXF." The server gives
the model the workflow as instructions. MCP apps that show prompts also offer `read_drawing`.

## MCP apps

These apps run the model and start Eisen's server themselves. You add the server once in their
settings.

> **Desktop apps don't see your shell's PATH.** If an app says it can't find `uv`, use the full path
> that `which uv` (or `where uv` on Windows) prints, for example `/home/you/.local/bin/uv`, as the
> command.

### Claude Code

The repository's `.mcp.json` registers the server as `eisen`. Open this folder in Claude Code and
approve the server when asked. `/mcp` shows whether it is connected. To use it from every folder:

```sh
claude mcp add --scope user eisen -- uv run --quiet --directory /path/to/eisen eisen-mcp
```

### Claude Desktop

Open *Settings → Developer → Edit Config*, which opens `claude_desktop_config.json`
(macOS: `~/Library/Application Support/Claude/`, Windows: `%APPDATA%\Claude\`), and add:

```json
{
  "mcpServers": {
    "eisen": {
      "command": "uv",
      "args": ["run", "--quiet", "--directory", "/path/to/eisen", "eisen-mcp"]
    }
  }
}
```

Restart Claude Desktop. Eisen's tools appear under the tools button in a new chat. If Eisen lives
in WSL, see [Windows with Eisen in WSL](#windows-with-eisen-in-wsl).

### Cursor, VS Code, Gemini CLI, Codex CLI

They take the same command and arguments in their own files:

| App | File | Format |
|---|---|---|
| Cursor | `~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` (one project) | The `mcpServers` block above |
| Gemini CLI | `~/.gemini/settings.json` | The `mcpServers` block above |
| VS Code (Copilot, agent mode) | `.vscode/mcp.json` | Key `servers` instead of `mcpServers`, plus `"type": "stdio"` |
| Codex CLI | `~/.codex/config.toml` | TOML, below |

```json
{
  "servers": {
    "eisen": {
      "type": "stdio",
      "command": "uv",
      "args": ["run", "--quiet", "--directory", "/path/to/eisen", "eisen-mcp"]
    }
  }
}
```

```toml
[mcp_servers.eisen]
command = "uv"
args = ["run", "--quiet", "--directory", "/path/to/eisen", "eisen-mcp"]
```

The first start can take a while if `uv sync` hasn't run yet. Run it first so the app doesn't time out.

### LM Studio

LM Studio runs local models and is an MCP client itself, so it is the simplest way to use a local
model with a window to chat in.

1. Install [LM Studio](https://lmstudio.ai) and download a model that supports tool use and vision
   (LM Studio marks both on the model card).
2. In the chat view's right-hand sidebar, open *Program → Install → Edit mcp.json* and add the
   `mcpServers` block from [Claude Desktop](#claude-desktop).
3. Load the model with a context length of 32k tokens or more, and turn on the `eisen` tools in the chat.

LM Studio asks before each tool call unless you allow the tool permanently.

### Open WebUI

Open WebUI connects to MCP servers by URL, so start Eisen's server over HTTP:

```sh
uv run eisen-mcp --http                       # serves http://127.0.0.1:8765/mcp
uv run eisen-mcp --http --host 0.0.0.0        # if Open WebUI runs in Docker or on another machine
```

In Open WebUI, open *Admin Settings → External Tools*, add a server of type *MCP (Streamable
HTTP)*, and enter the URL: `http://127.0.0.1:8765/mcp`, or `http://host.docker.internal:8765/mcp`
from a Docker container. Then enable the tool in a chat with a model that supports tool calls.

Bound to `127.0.0.1`, the server only accepts requests addressed to localhost, so a container needs
`--host 0.0.0.0`. The server has **no authentication**: on `0.0.0.0` anyone who can reach the port
can read and write files with your account. Use it only on a trusted network.

Whether Open WebUI passes the tools' images on to the model depends on its version. If the model
says it can't see the drawing, use LM Studio or `eisen-agent` instead.

## Models without an MCP app: `eisen-agent`

Local model servers (Ollama, llama.cpp, vLLM) and hosted APIs offer the OpenAI chat-completions
API but no MCP client. `eisen-agent` is that client. It offers Eisen's tools to the model, runs the
calls the model makes, sends back the results and images, and prints the model's answer. Then you
can reply, for example with the material or thickness when the drawing doesn't print them. Type
`exit` or press Ctrl-D to stop.

```sh
uv run eisen-agent --base-url <endpoint>/v1 --model <name> "Read samples/mounting_plate.pdf and export it to DXF"
```

| Option | Default | Use |
|---|---|---|
| `--base-url` | `$EISEN_LLM_BASE_URL`, else `http://localhost:11434/v1` (Ollama) | The endpoint, up to `/v1` |
| `--model` | `$EISEN_LLM_MODEL` | The model name as the server knows it |
| `--api-key` | `$EISEN_LLM_API_KEY`, else `$OPENAI_API_KEY` | Hosted APIs; local servers need none |
| `--no-images` | off | For models without vision |
| `--keep-images` | 3 | Images kept in the conversation; older ones are replaced by a note |
| `--inline-refs` | off | For servers that reject the tool schemas (an error about `$ref` or `$defs`) |
| `--max-steps` | 80 | Model turns per message before it stops |
| `--mcp-url` | in-process | Use a running `eisen-mcp --http` server instead |
| `--once` | off | Answer the first message and exit, for scripts |
| `--temperature` | 0 | Sampling temperature |

Each tool call is printed to stderr, so you can follow what the model does.

Eisen's tool definitions take about 10,000 tokens, and each image a few thousand more. **Give the
model a context window of 32k tokens or more**, or it will lose the start of the conversation.

### Ollama

```sh
# install from https://ollama.com, then:
ollama pull qwen3-vl:8b                         # or any model tagged "tools" and "vision"
OLLAMA_CONTEXT_LENGTH=32768 ollama serve        # skip if Ollama already runs as a service; set the variable there
uv run eisen-agent --model qwen3-vl:8b "Read samples/mounting_plate.pdf and export it to DXF"
```

Ollama's default context is much smaller than Eisen needs, and its OpenAI-compatible endpoint
can't change it per request, so set `OLLAMA_CONTEXT_LENGTH` for the server. On Linux, where Ollama
runs as a systemd service, add it with `sudo systemctl edit ollama` (`Environment="OLLAMA_CONTEXT_LENGTH=32768"`),
then restart the service.

### llama.cpp

```sh
llama-server -m model.gguf --mmproj mmproj.gguf --jinja -c 32768 --port 8080
uv run eisen-agent --base-url http://localhost:8080/v1 --model local "..."
```

`--jinja` turns on tool calls and `--mmproj` loads the vision part of the model. llama-server
serves one model, so any `--model` name works.

### vLLM

For a GPU server that the whole shop can use:

```sh
vllm serve Qwen/Qwen3-VL-8B-Instruct --enable-auto-tool-choice --tool-call-parser hermes --max-model-len 32768
uv run eisen-agent --base-url http://gpu-server:8000/v1 --model Qwen/Qwen3-VL-8B-Instruct "..."
```

The tool-call parser depends on the model family; vLLM's documentation lists which one to use.

### LM Studio's server

LM Studio also serves the OpenAI API (*Developer → Start server*), if you prefer the terminal:

```sh
uv run eisen-agent --base-url http://localhost:1234/v1 --model <model id from LM Studio> "..."
```

### Hosted APIs (OpenAI, OpenRouter, Gemini)

```sh
export EISEN_LLM_API_KEY=...                    # never put the key in a file in this repository
uv run eisen-agent --base-url https://api.openai.com/v1 --model <model> "..."
uv run eisen-agent --base-url https://openrouter.ai/api/v1 --model <provider/model> "..."
uv run eisen-agent --base-url https://generativelanguage.googleapis.com/v1beta/openai --model <gemini model> "..."
```

Any other provider with an OpenAI-compatible endpoint works the same way. If it rejects the tool
definitions, add `--inline-refs`.

To avoid typing the options each time, set them once:

```sh
export EISEN_LLM_BASE_URL=http://localhost:11434/v1 EISEN_LLM_MODEL=qwen3-vl:8b
uv run eisen-agent
```

## Windows with Eisen in WSL

A Windows app (Claude Desktop, LM Studio, Cursor) can start the server inside WSL:

```json
{
  "mcpServers": {
    "eisen": {
      "command": "wsl.exe",
      "args": ["bash", "-lc", "uv run --quiet --directory /home/you/eisen eisen-mcp"]
    }
  }
}
```

`bash -lc` loads your login shell, so WSL finds `uv`. The model then sees WSL paths: a drawing in
`C:\Drawings` is `/mnt/c/Drawings`. Ollama or LM Studio running on Windows is reachable from WSL
at the Windows host's address, or at `localhost` with WSL's mirrored networking.

## Choosing a model

- **Tool calls are required.** Without them the model can't use Eisen. In Ollama, look for the
  *tools* tag; in LM Studio, the tool-use badge.
- **Vision is needed for drawings.** The overview, zoomed regions and the overlay are images.
  Without vision (`--no-images`), the model works from the PDF's text and vector geometry only.
- **Bigger reads better.** Hosted frontier models read complex drawings reliably. Small local
  models (4–8B) misread more often and sometimes loop. The checks catch values that don't match the
  printed text or the drawn lines, so a weak model gives more blocked parts, not more wrong DXFs. A
  missed hole is caught on vector PDFs, but on images only through callout counts.
- **Memory.** On a 6 GB GPU, models up to about 4B fit at 4-bit; 7–8B models partly run on the CPU
  and are slower. A larger GPU on the network, served with vLLM or Ollama, can serve every operator.
- **Measure before production.** Run your own drawings through each model you consider, and compare
  the DXFs with approved ones (docs/03, Evaluation).

## A public server

A server on the internet can't see the files on your computer or phone, and the files it writes stay
with it. With `--data`, Eisen serves them through **workspaces** instead:

```sh
eisen-mcp --http --host 0.0.0.0 --port 7860 --data /srv/eisen --public-url https://eisen.example.com
```

- `https://…/mcp` is the MCP endpoint. Add it as a custom connector in Claude (Settings → Connectors),
  and it works in Claude on the web, the desktop app and the phone app.
- `https://…/` starts a workspace: a page at `/w/<id>` to upload drawings to (from a phone too) and
  download the exports from. The model can also start one with the `new_workspace` tool and send
  you the link.
- Tools take paths like `<id>/plate.pdf` and reach nothing outside the workspaces. Exports go to
  `<id>/eisen_out/` and come back with download links.
- In apps that show MCP Apps (claude.ai, the Claude desktop and phone apps), `export_dxf` and
  `write_job_file` show the files in the chat with download buttons.
- A drawing attached to the chat can't reach the server, but the model can still read it and export:
  without the drawing, the check can't compare the reading with the drawn lines, and the report says
  so. Material, thickness and quantity are optional; the report flags them when missing.
- A workspace is deleted 7 days after its last use (`--keep-days`).
- Limits, since anyone can use it: uploads are PDFs and images up to 30 MB, checked by their content,
  and up to 200 MB a workspace. When the server runs short of space (1 GB for all workspaces), the
  least recently used workspaces are deleted to make room. It reads PDFs of up to 100 pages and images
  of up to 60 million pixels, and runs two tool calls at a time: a call waits up to a minute for its
  turn, then says the server is busy. The defaults are in `Hosting` in `src/eisen/hosted.py`.

There are no accounts: whoever has a workspace's link can open it, and anyone can use the server.
Don't upload drawings to a server you don't run, unless the customer allows it.

### Deploy on every push (free, on Render)

[Render](https://render.com/docs/free) builds the [Dockerfile](Dockerfile) from the GitHub repository and
redeploys on every push. Set it up once, in the Render dashboard:

1. New → Web Service, connect GitHub and pick this repository.
2. Language **Docker**, branch `master`, instance type **Free**.
3. Under Advanced, set the health check path to `/health` and Auto-Deploy to **Off**. No environment
   variables are needed.
4. Copy the service's **Deploy Hook** (Settings → Deploy) into the GitHub repository as the Actions
   secret `RENDER_DEPLOY_HOOK`. The [workflow](.github/workflows/test.yml) calls it after the tests pass
   on `master`, so only tested code goes live. (Render's own "After CI Checks Pass" didn't trigger
   here; the hook doesn't depend on Render seeing the checks.)
5. In Claude, Settings → Connectors → Add custom connector, with `https://<service>.onrender.com/mcp`
   (the address is shown on the service's page). A connector added on claude.ai also shows up in the
   desktop app and the phone app.

A push is live about 10 minutes later (tests, then Render's build). The workflow then waits until the
server's `/version` reports the pushed commit and checks it with
[`scripts/smoke_test.py`](scripts/smoke_test.py), which exports a small part through a real MCP client:
a deploy that breaks the server turns the run red. Connected apps see new tools and instructions in
their next conversation.

The free instance has 512 MB of memory and 0.1 CPU, so large sheets take a while. It sleeps after
15 minutes without traffic and the next request wakes it, which takes about a minute. **Its disk is
wiped on every sleep, restart and deploy**, workspaces included: download what you export right away.

Don't keep it awake with an uptime pinger. A Render workspace gets 750 free instance hours a month
for all its free services together, and running out suspends every one of them until the month ends.
To keep the server awake, and its files, use a paid instance with a persistent disk.

## Where drawings go

| Setup | What leaves the machine |
|---|---|
| Claude Code, Claude Desktop, Cursor, VS Code, Gemini CLI, Codex CLI | The drawing's text and rendered images go to the app's model provider |
| `eisen-agent` with a hosted API | The same, to that provider |
| LM Studio, Ollama, llama.cpp, vLLM on your machine or network | Nothing |
| Open WebUI | Depends on the model you pick in it |
| A public server | The drawing goes to the server's workspace (kept until it expires), and its text and images to the app's model provider |

NFR-9 in [docs/01-requirements-specification.md](docs/01-requirements-specification.md) makes this
an installation choice. Use hosted models only for drawings the customer allows to be shared.

## Troubleshooting

| Symptom | Fix |
|---|---|
| The app can't start the server, or "uv: not found" | Use the full path to `uv` as the command; run `uv sync` once in this folder first |
| The server starts but no tools appear | Restart the app after editing its settings; check its MCP log (Claude Code: `/mcp`) |
| `eisen-agent`: connection refused | The model server isn't running, or `--base-url` is wrong; it must end in `/v1` |
| The model answers without calling any tool | It doesn't support tool calls, or the server needs tool calls turned on (llama.cpp: `--jinja`; vLLM: `--enable-auto-tool-choice`) |
| The model forgets the drawing or the instructions | The context window is too small; set 32k or more (Ollama: `OLLAMA_CONTEXT_LENGTH`) |
| An error about `$ref` or `$defs` | Add `--inline-refs` |
| The model says it can't see images | Pick a vision model; in llama.cpp load `--mmproj`; or use `--no-images` with vector PDFs |
| "stopped after 80 model turns" | The model looped; try a larger model, or raise `--max-steps` |
| Open WebUI can't reach the server | Start it with `--host 0.0.0.0` when Open WebUI runs in Docker, and use `host.docker.internal` |
| Tool calls fail on a path | Paths are on the machine where the server runs (in WSL: `/mnt/c/...` for Windows files) |

`uv run python scripts/mcp_call.py --list` checks the server alone, through a real MCP connection.

## The workflow

| Step | Tool | What it does |
|---|---|---|
| 1 | `list_drawings` | Lists the drawings in a folder, for a batch. |
| 2 | `open_drawing` | Page sizes, line widths, unit and scale hints, and an overview image with a grid. |
| 3 | `get_text`, `get_geometry`, `view_region` | Text items with ids, exact drawn lines, arcs and circles (in sheet mm), and zoomed images. |
| 3a | `place_view` | Finds where the flat view is on the sheet (origin, scale, rotation) from the outline's printed size and a rough region. |
| 4 | | The model writes the part JSON. Each value cites a text id (`printed`), a calculation from printed values (`derived`), a stated rule (`assumed`) or a measurement (`scaled`). |
| 5 | `check_part` | Runs every check and returns blocking problems, items to review and information, and a `part_ref`. |
| 6 | `overlay_part` | Draws the reading in red over the drawing. Takes the `part_ref`, so the part is not sent again. |
| 7 | `export_dxf` | Writes the DXF, a copy of the part JSON and the approval report from the `part_ref`, reusing its check. It refuses while anything blocks. When one drawn shape is several items (the same plate in steel and in rubber), `items` exports each as a part of its own. |
| 8 | `write_job_file` | Writes one CSV for a batch, grouped by material and thickness for nesting. |

`uv run eisen schema` prints the JSON schema of the part format.

## What the checks catch

**Against the printed text.** Every cited text must exist and contain the value. A `derived` value
must equal its calculation. Callout counts such as `4×Ø6.6` must match the number of features that
cite them.

**Against the drawn geometry (vector PDFs).** Each feature, placed on the sheet, must lie within
0.05 mm of the drawn lines, or within what the sheet can show when that is coarser: many AutoCAD
exports round every coordinate to a 600 dpi grid (0.042 mm on the sheet), so at 1:7.4 the drawing
is only good to about 0.6 mm on the part. The placement is first fitted to the drawn outline, so a
hand-measured origin and scale do not count against the features. Every thick line inside the part must belong to some feature, so a hole
the reading missed is reported. Features with any value that was not printed are held to this
strictly: a mismatch blocks.

**Against the drawn ink (images and scans).** Eisen locates each stroke's centre to a fraction of a
pixel and reports how far each contour lies from it. On a 6.4 px/mm screenshot of the mounting plate
the contours were within 0.024 mm. At that resolution it catches a hole moved 0.3 mm or a diameter
0.2 mm wrong. It also fits the placement to the drawn outline and gives the corrected
`source.view` if the measured one is off.

**Plausibility.** It checks for cutouts outside the part, overlapping cutouts, webs thinner than the
material, and near-equal sizes (4 against 4.123). When the drawing prints a mass, the computed mass
must agree with it.

**The DXF itself.** After writing, Eisen reads the file back and checks it: version, units, extents,
one closed outer contour, closed inner contours, direction, areas and layers.

## Output

For each part, in `eisen_out/` beside the drawing (or `$EISEN_OUT_DIR`):

| File | Contents |
|---|---|
| `<id>_<material>_<thickness><unit>.dxf` (material and thickness left out when not given) | AutoCAD 2000 ASCII DXF, in mm or inches. Outer contour on `CUT_OUTER` (counter-clockwise), cutouts on `CUT_INNER` (clockwise), as closed polylines with true arcs and circles. |
| `….mdf.json` | The part description that was exported. |
| `….report.md` | The approval report: values and their sources, items to review, check results. |
| `….export.json` | The check results, for the job file. |

`export_dxf` also takes `profile="r12"` for old software (R12 has no unit field, so set the unit in
the nester) and `profile="circles-as-polylines"` for nesters that do not accept circles.

## Command line

The same functions work without a model, for scripting and testing:

```sh
uv run eisen open samples/mounting_plate.pdf --out out/
uv run eisen text samples/mounting_plate.pdf
uv run eisen check part.mdf.json
uv run eisen export part.mdf.json --out out/
uv run eisen job out/*.mdf.json --out out/job.csv
uv run eisen samples samples/          # regenerate the sample drawings
```

`scripts/mcp_call.py` calls any tool through a real MCP connection, the way an MCP client does.

## Limitations

- **Flat parts only.** Bends, flanges and unfolding are not handled.
- **Supported cutouts:** circles, slots, rectangles with corner radii, and closed profiles of lines
  and arcs. A profile outline carries a single source for all of its geometry.
- **No OCR.** On images and scans, the model reads the printed values by eye and the check can't
  confirm them against a text layer. The report says so, and a person must confirm them.
- **Images have no coverage check.** A hole drawn on an image but missing from the reading shows
  up only through the callout count (`4×` with three holes) and the overlay.
- **Tested on generated drawings and one screenshot.** Real scans, with skew, noise and printer
  distortion, have not been tested yet.

## Documents

- [docs/01-requirements-specification.md](docs/01-requirements-specification.md): requirements with their status, the DXF specification, constraints
- [docs/02-architecture-and-workflow.md](docs/02-architecture-and-workflow.md): architecture, workflows, data, deployment per model setup
- [docs/03-system-design.md](docs/03-system-design.md): design of each stage, reader options, evaluation, risks, roadmap

## Licence

Apache License 2.0: see [LICENSE](LICENSE).
