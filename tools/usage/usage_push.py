"""Uploads this job's usage lines to the private usage repo (one file per job). Never fails the job.

Env: USAGE_TOKEN (fine-grained PAT, Contents write on that repo), USAGE_REPO ("owner/name"), TB_USAGE_SOURCE.
Without the token or repo it only says so.
"""
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
import usage_log  # noqa: E402


def main() -> int:
    f = usage_log.file()
    if not f.exists() or not f.read_text().strip():
        print("usage: nothing to send")
        return 0
    token, repo = os.environ.get("USAGE_TOKEN", ""), os.environ.get("USAGE_REPO", "")
    if not token or not repo:
        print("usage: not sent (USAGE_TOKEN or USAGE_REPO is not set)")
        return 0
    src = os.environ.get("TB_USAGE_SOURCE") or "unknown"
    name = "-".join(os.environ.get(k, "x") for k in ("GITHUB_WORKFLOW", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_JOB"))
    name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name)
    path = f"data/{src}/{time.strftime('%Y-%m-%d', time.gmtime())}/{name}.jsonl"
    body = json.dumps({"message": f"usage: {src} {name}", "content": base64.b64encode(f.read_bytes()).decode(),
                       "committer": {"name": "kuldeepz", "email": "14367796+kuldeepz@users.noreply.github.com"}}).encode()
    for attempt in range(4):
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/contents/{path}", data=body, method="PUT", headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "usage-push"})
        try:
            urllib.request.urlopen(req, timeout=30).read()
            print(f"usage: sent {len(f.read_text().splitlines())} calls")
            return 0
        except urllib.error.HTTPError as e:
            if e.code == 422:                                       # path already exists: this job's usage was sent
                print("usage: already sent")
                return 0
            if e.code in (409, 502, 503) and attempt < 3:
                time.sleep(2 * (attempt + 1))
                continue
            print(f"usage: not sent (HTTP {e.code})")
            return 0
        except Exception as e:                                  # noqa: BLE001
            print(f"usage: not sent ({type(e).__name__})")
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
