"""Deploy Eisen to a Hugging Face Space, which builds the Dockerfile and serves the public MCP server.

    HF_TOKEN=hf_... uv run --no-project --with huggingface_hub python scripts/deploy_space.py <owner>/<space>

The GitHub workflow (.github/workflows/deploy.yml) runs this on every push to master. The Space is created if it
doesn't exist. Only what the image needs is uploaded, with deploy/hf-space/README.md as the Space's README.
--stage DIR writes those files to DIR instead, for a look or a local build.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ["Dockerfile", ".dockerignore", "pyproject.toml", "uv.lock", "LICENSE"]
FOLDERS = ["src"]


def stage(to: Path) -> None:
    to.mkdir(parents=True, exist_ok=True)
    for f in FILES:
        shutil.copy2(ROOT / f, to / f)
    for d in FOLDERS:
        shutil.copytree(ROOT / d, to / d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info"), dirs_exist_ok=True)
    shutil.copy2(ROOT / "deploy" / "hf-space" / "README.md", to / "README.md")


def space_url(space: str) -> str:
    """The address Hugging Face serves a Space at: owner-name.hf.space."""
    return "https://" + re.sub(r"[^a-z0-9]+", "-", space.lower().replace("/", "-")).strip("-") + ".hf.space"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("space", nargs="?", help="<owner>/<space> on Hugging Face")
    ap.add_argument("--stage", metavar="DIR", help="only write the files the Space gets to DIR")
    a = ap.parse_args(argv)
    if a.stage:
        stage(Path(a.stage))
        print(f"staged in {a.stage}")
        return 0
    if not a.space or "/" not in a.space:
        ap.error("give the Space as <owner>/<space>")
    token = os.environ.get("HF_TOKEN")
    if not token:
        ap.error("set HF_TOKEN to a Hugging Face token with write access")
    from huggingface_hub import HfApi

    api = HfApi(token=token)
    api.create_repo(a.space, repo_type="space", space_sdk="docker", exist_ok=True)
    rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    with tempfile.TemporaryDirectory() as tmp:
        stage(Path(tmp))
        api.upload_folder(repo_id=a.space, repo_type="space", folder_path=tmp, delete_patterns=["src/**"],
                          commit_message=f"Deploy {rev or 'local'}")
    url = space_url(a.space)
    print(f"Deployed {rev} to https://huggingface.co/spaces/{a.space}\nMCP connector: {url}/mcp\nUploads: {url}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
