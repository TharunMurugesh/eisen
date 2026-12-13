---
title: Eisen
emoji: 📐
colorFrom: blue
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
license: apache-2.0
short_description: Sheet metal drawings to verified parts and DXF, over MCP
---

# Eisen

An MCP server that turns sheet metal drawings (PDF or image) into a verified part description and a
nesting-ready DXF. Your AI assistant reads the drawing; Eisen measures, checks and writes the files.

- **Connect:** add `https://<this space>.hf.space/mcp` as a custom connector in Claude
  (Settings → Connectors). It then works on the web, in the desktop app and on the phone.
- **Upload drawings:** open `https://<this space>.hf.space/`, start a workspace, upload, and paste the
  line it gives you into the chat. Or ask the assistant for an upload link.

This Space is deployed from the GitHub repository on every push; change the code there, not here.
Workspaces are deleted 7 days after their last use, and when the Space restarts.

Apache-2.0.
