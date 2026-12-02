"""Counts every LLM call (tokens, provider, resource name) for the usage dashboard.

Only numbers and names are recorded: never a prompt, an answer, a key, an endpoint or a deployment (model) name.
Azure resources are named by the pool entry ("r1", "r2", ...) or TB_RESOURCE; OpenRouter by its public model id.
It records only inside GitHub Actions (or when TB_USAGE_FILE is set), so a local dry run writes nothing.
Loaded by sitecustomize.py (PYTHONPATH=tools/usage), so it covers every python process of a job, child scripts included.
"""
from __future__ import annotations

import functools
import json
import os
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

_LOCK = threading.Lock()
_DONE = False


def enabled() -> bool:
    return bool(os.environ.get("TB_USAGE_FILE") or os.environ.get("GITHUB_ACTIONS") == "true")


def file() -> Path:
    return Path(os.environ.get("TB_USAGE_FILE") or Path(os.environ.get("RUNNER_TEMP") or "/tmp") / "tb-usage.jsonl")


def _host(u: str) -> str:
    return (urlparse(u if "//" in u else "//" + u).hostname or "").lower()


def resource_for(host: str) -> str:
    """Name of the Azure resource behind `host`: the GEMINI_POOL entry that matches, else TB_RESOURCE, else 'azure'."""
    try:
        for i, e in enumerate(json.loads(os.environ.get("GEMINI_POOL") or "[]")):
            if _host(str(e.get("endpoint", ""))) == host:
                return str(e.get("name") or f"r{i + 1}")
    except Exception:                                           # noqa: BLE001
        pass
    return os.environ.get("TB_RESOURCE") or "azure"


def write(row: dict) -> None:
    if not enabled():
        return
    base = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "source": os.environ.get("TB_USAGE_SOURCE") or "unknown",
            "workflow": os.environ.get("GITHUB_WORKFLOW", ""), "run": os.environ.get("GITHUB_RUN_ID", ""),
            "job": os.environ.get("GITHUB_JOB", ""), "task": os.environ.get("TB_USAGE_TASK") or Path(sys.argv[0] or "python").stem}
    line = json.dumps({**base, **row}, separators=(",", ":"))
    try:
        with _LOCK, file().open("a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _num(x) -> int:
    return int(x) if isinstance(x, (int, float)) else 0


def from_response(host: str, resp, ok: bool = True, err: str = "") -> dict:
    u = getattr(resp, "usage", None)
    extra = (getattr(u, "model_extra", None) or {}) if u is not None else {}
    cdet, pdet = getattr(u, "completion_tokens_details", None), getattr(u, "prompt_tokens_details", None)
    openrouter = "openrouter" in host
    return {"kind": "chat", "provider": "openrouter" if openrouter else "azure",
            "resource": "openrouter" if openrouter else resource_for(host),
            "model": (getattr(resp, "model", None) or "") if openrouter else "azure",
            "prompt": _num(getattr(u, "prompt_tokens", 0)), "completion": _num(getattr(u, "completion_tokens", 0)),
            "reasoning": _num(getattr(cdet, "reasoning_tokens", 0)), "cached": _num(getattr(pdet, "cached_tokens", 0)),
            "usd": round(float(extra.get("cost") or 0), 6), "ok": ok, "err": err}


def record_video(model: str, seconds: float, usd: float, source: str = "openrouter") -> None:
    write({"kind": "video", "provider": "openrouter", "resource": "openrouter", "model": model,
           "seconds": round(float(seconds or 0), 2), "usd": round(float(usd or 0), 4), "ok": True, "err": ""})


def _wrap(orig):
    def host_of(self) -> str:
        try:
            return str(self._client.base_url.host or "").lower()
        except Exception:                                       # noqa: BLE001
            return ""

    def failed(self, e: Exception) -> None:
        h = host_of(self)
        write({"kind": "chat", "provider": "openrouter" if "openrouter" in h else "azure",
               "resource": "openrouter" if "openrouter" in h else resource_for(h), "model": "", "prompt": 0, "completion": 0,
               "reasoning": 0, "cached": 0, "usd": 0, "ok": False, "err": f"{type(e).__name__} {getattr(e, 'status_code', '')}".strip()})

    if getattr(orig, "_tb_async", False) or __import__("inspect").iscoroutinefunction(orig):
        @functools.wraps(orig)
        async def awrapper(self, *a, **kw):
            try:
                resp = await orig(self, *a, **kw)
            except Exception as e:                              # noqa: BLE001
                failed(self, e)
                raise
            if not kw.get("stream"):
                write(from_response(host_of(self), resp))
            return resp
        return awrapper

    @functools.wraps(orig)
    def wrapper(self, *a, **kw):
        try:
            resp = orig(self, *a, **kw)
        except Exception as e:                                  # noqa: BLE001
            failed(self, e)
            raise
        if not kw.get("stream"):
            write(from_response(host_of(self), resp))
        return resp
    return wrapper


def install() -> bool:
    """Patch the OpenAI SDK's chat completions (sync and async). Safe to call twice; False when there is nothing to patch."""
    global _DONE
    if _DONE or not enabled():
        return _DONE
    try:
        from openai.resources.chat import completions as c
    except Exception:                                           # noqa: BLE001
        return False
    for cls in (c.Completions, c.AsyncCompletions):
        cls.create = _wrap(cls.create)
    _DONE = True
    return True
