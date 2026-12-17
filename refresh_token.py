"""Renew each Instagram access token (they expire after 60 days) and save it back to GitHub Secrets.

Runs every week from .github/workflows/refresh-token.yml.
Needs the secret GH_PAT (a GitHub token allowed to edit this repo's secrets).
"""
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

cfg = json.loads((Path(__file__).resolve().parent / "config.json").read_text(encoding="utf-8"))
failed = False
for name, acc in cfg["accounts"].items():
    token = os.environ.get(acc["token_env"])
    if not token:
        print(f"[{name}] no token yet - skipped")
        continue
    if not token.startswith("IG"):
        print(f"[{name}] Unified-login token: expiry is set in the Meta app configuration - skipped")
        continue
    try:
        url = f"https://graph.instagram.com/refresh_access_token?grant_type=ig_refresh_token&access_token={token}"
        with urllib.request.urlopen(url, timeout=60) as r:
            data = json.loads(r.read())
        subprocess.run(["gh", "secret", "set", acc["token_env"]], input=data["access_token"].encode(), check=True)
        print(f"[{name}] token renewed, valid {data.get('expires_in', 0) // 86400} more days")
    except Exception as e:
        failed = True
        print(f"[{name}] FAILED to renew token: {e}", file=sys.stderr)
sys.exit(1 if failed else 0)
