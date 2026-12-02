"""Command line entry point (used locally and by GitHub Actions).

  python -m agents.cli idea "title" [--notes ...]     store an idea only (no writing)
  python -m agents.cli status                          tracker summary
  python -m agents.cli write T001 T002 | "new topic"   run agent teams (parallel when >1)
         [--no-pr] [--no-build]
  python -m agents.cli event payload.json              handle a Telegram event dispatched by the worker
  python -m agents.cli finalize --pr 12 --merged true  PR closed: mark published/rejected, forget upload references
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import mimetypes
import re
import sys

from . import gitops
from .intake import describe, file_ref, notify_unsupported, route, summarize_upload
from .llm import make_llm
from .orchestrator import run_write
from .roles.head import Head
from .settings import ROOT, SITE_URL, env
from .telegram import Telegram, esc
from .topics import Tracker
from .video import request_video, set_code, set_code_video, set_video

log = logging.getLogger("tb.cli")
ID_RE = re.compile(r"^T\d{3,}$", re.I)


def _add_to(t: Tracker, items: list[dict], source: str, status: str, files: list[dict] | None = None) -> list:
    out = []
    for it in items:
        dup = t.similar(it["title"], 0.6)
        topic = t.add(it["title"], notes=it.get("notes", ""), tags=it.get("tags", []), source=source, status=status)
        topic["files"] = list(files or [])
        topic["private_files"] = bool(files)
        out.append((dict(topic), [(round(s, 2), d["id"], d["title"], d["status"]) for s, d in dup[:2]]))
    return out


def add_ideas(items: list[dict], source: str, status: str = "idea", files: list[dict] | None = None) -> list[dict]:
    return gitops.sync_tracker(lambda t: _add_to(t, items, source, status, files), f"tracker: add {len(items)} {status}(s)")


# ---- ops/ideas.txt: one-line ideas the owner commits on github.com; the AI expands them into topics.
INBOX = ROOT / "ops" / "ideas.txt"
INBOX_HEADER = ("# One blog idea per line, in your own words. Commit this file and the bot turns each line into a\n"
                "# topic (title, notes, tags) in topics.json, then removes the line. Lines starting with # are ignored.\n"
                "# This file is public: don't put anything private here.\n")
EXPAND_SYSTEM = """You turn the owner's one-line blog idea into a topic for tinybrains.ai, an AI engineering blog written
in the voice of a principal engineer. Keep the owner's intent; do not change the subject.
Return JSON: {"title": "clear working title, max 90 chars", "notes": "2-4 sentences: the angle, what to cover, what the
reader should be able to do after, and any claims to verify. No invented facts or numbers.", "tags": ["3-5 lowercase tags"]}"""


def read_inbox() -> list[str]:
    if not INBOX.exists():
        return []
    return [l.strip() for l in INBOX.read_text().splitlines() if l.strip() and not l.lstrip().startswith("#")]


async def expand_idea(llm, line: str) -> dict:
    try:
        r = await llm.json("pm", EXPAND_SYSTEM, line[:500])
        title = str(r.get("title") or "").strip()
        tags = [str(x).lower()[:30] for x in (r.get("tags") or []) if str(x).strip()][:5]
        return {"title": title or line[:200], "notes": f"Owner's idea: {line[:300]}\n{str(r.get('notes') or '').strip()}".strip(),
                "tags": tags}
    except Exception as e:  # noqa: BLE001  an LLM hiccup must not lose the owner's line
        log.warning("could not expand idea: %s", type(e).__name__)
        return {"title": line[:200], "notes": "", "tags": []}


async def process_inbox(tg: Telegram | None = None) -> list:
    lines = read_inbox()
    if not lines:
        return []
    llm = make_llm()
    items = await asyncio.gather(*(expand_idea(llm, l) for l in lines))

    def mut(t: Tracker):
        added = _add_to(t, list(items), "ideas.txt", "idea")
        left = [l for l in (INBOX.read_text().splitlines() if INBOX.exists() else [])
                if l.strip() and not l.lstrip().startswith("#") and l.strip() not in lines]
        INBOX.write_text(INBOX_HEADER + "".join(l + "\n" for l in left))
        return added
    added = gitops.sync_tracker(mut, f"tracker: add {len(lines)} idea(s) from ideas.txt", extra_paths=[str(INBOX)])
    (tg or Telegram()).send("📥 From ideas.txt:\n" + fmt_added(added) + "\n\nSend /write T00x when you want one written.")
    return added


def fmt_added(added) -> str:
    lines = []
    for topic, dups in added:
        lines.append(f"💡 Stored <b>{topic['id']}</b> {esc(topic['title'])}")
        for s, did, dt, dst in dups:
            lines.append(f"   ↳ similar to {did} ({dst}): {esc(dt)}")
    return "\n".join(lines)


async def write_from_text(text: str, tg: Telegram) -> None:
    ids = [w.upper() for w in re.split(r"[\s,]+", text.strip()) if ID_RE.match(w)]
    if not ids:
        topics = await Head(make_llm()).split(text)
        if not topics:
            tg.send("I couldn't find a topic in that. Try /write <topic>.")
            return
        ids = [t["id"] for t, _ in add_ideas(topics, "telegram", status="queued")]
    await run_write(ids)


async def handle_event(payload: dict) -> None:
    tg = Telegram(payload.get("chat_id"))
    kind, text = payload.get("kind", "message"), (payload.get("text") or "").strip()

    if kind == "video":                                # from the video pipeline: the post's video is on YouTube
        set_video(str(payload.get("topic", "")), str(payload.get("youtube", "")), tg)
        return
    if kind == "codevideo":                            # from the video pipeline: the agent coding video is on YouTube
        set_code_video(str(payload.get("topic", "")), str(payload.get("youtube", "")), tg)
        return
    if kind == "code":                                 # from the video pipeline: the post's example code is in the examples repo
        set_code(str(payload.get("topic", "")), str(payload.get("folder", "")), tg)
        return
    if kind == "write":
        await write_from_text(text, tg)
        return

    if kind == "rewrite":
        ids = [w.upper() for w in re.split(r"[\s,]+", text) if ID_RE.match(w)]
        if not ids:
            tg.send("Usage: /rewrite T001 (a published topic id; see /topics)")
            return
        await run_write(ids, rewrite=True)
        return

    if kind == "upload":
        f = payload["file"]
        tg.typing()
        data, fname = tg.download(f["id"])
        name = f.get("name") or fname
        mime = f.get("mime") or mimetypes.guess_type(name)[0] or ""
        llm = make_llm()
        content = await describe(llm, name, data, mime)
        if not content.strip():
            notify_unsupported(tg, name)
            return
        idea = await summarize_upload(llm, content, text)
        r = await route(llm, text) if text else {"intent": "store_idea"}
        status = "queued" if r["intent"] == "write_now" else "idea"
        added = add_ideas([{"title": idea.get("title") or name, "notes": idea.get("notes", ""), "tags": idea.get("tags", [])}],
                          "upload", status=status, files=[file_ref(f["id"], name, mime)])
        topic = added[0][0]
        tg.send(fmt_added(added) + f"\n📎 {esc(name)}: read in memory when the post is written; never stored in GitHub.")
        if status == "queued":
            await run_write([topic["id"]])
        return

    # free text
    llm = make_llm()
    r = await route(llm, text)
    if r["intent"] == "store_idea" and r["topics"]:
        tg.send(fmt_added(add_ideas(r["topics"], "telegram")))
    elif r["intent"] == "write_now" and r["topics"]:
        ids = [t["id"] for t, _ in add_ideas(r["topics"], "telegram", status="queued")]
        await run_write(ids)
    elif r["intent"] == "status":
        tg.send(esc(Tracker().summary()))
    else:
        tg.send(esc(await Head(llm).chat(text, Tracker().summary())))


def finalize(pr: int, merged: bool) -> None:
    tg = Telegram()
    holder: dict = {}

    def mut(t: Tracker):
        topic = t.by_pr(pr)
        if not topic:
            return
        holder["rewrite"] = bool(topic.get("rewriting"))
        if merged:
            t.set(topic, "published", url=f"{SITE_URL}/posts/{topic['slug']}/", rewriting=False, files=[], private_files=False)
        elif holder["rewrite"]:   # rejected rewrite: the previous version stays live
            t.set(topic, "published", rewriting=False)
        else:
            t.set(topic, "rejected")  # upload refs kept so /write can retry with them
        holder.update(topic)

    gitops.sync_tracker(mut, f"tracker: PR #{pr} {'published' if merged else 'rejected'}")
    if not holder:
        return
    if merged and holder["rewrite"]:
        tg.send(f"🎉 Rewrite published: <b>{esc(holder['title'])}</b>\n{holder['url']}\n(same URL, live in ~2 min)")
    elif holder["rewrite"]:
        tg.send(f"↩️ Rewrite of {holder['id']} discarded; the current version stays live. /rewrite {holder['id']} to try again.")
    elif merged:
        tg.send(f"🎉 Published <b>{esc(holder['title'])}</b>\n{holder['url']}\n(live in ~2 min once Pages deploys)")
    else:
        tg.send(f"🗑 Rejected {holder['id']} {esc(holder['title'])}. Send /write {holder['id']} to try again.")
    if merged and not holder.get("youtube"):          # a rewrite keeps its existing video
        try:
            if request_video(holder):
                tg.send("🎬 Making the 5-minute video for this post; the video bot will send a preview to publish.")
        except Exception as e:  # noqa: BLE001  a video hiccup never affects the published post
            log.warning("video request failed: %s", type(e).__name__)


async def check_models() -> int:
    """Ping every configured model with a tiny prompt (a fraction of a cent on paid models). Names stay out of the report."""
    from .llm import AZURE_TIERS, LLM, azure_deployment, load_role
    import yaml
    from .settings import MODELS_FILE

    llm = LLM()
    lines, ok = [], True
    msgs = [{"role": "user", "content": "Reply with exactly: OK"}]
    tiers = {"mini (writer)": "mini", "architect (Senior brief + review)": "architect"}
    for label, tier in tiers.items():
        own = env(AZURE_TIERS[tier][0])
        if not llm._az or not azure_deployment(tier):
            lines.append(f"⚪ Paid {label}: not configured"); ok = ok and tier != "mini"; continue
        kw = dict(model=azure_deployment(tier), messages=msgs, max_completion_tokens=4000, reasoning_effort="low")
        try:
            try:
                r = await llm._az.chat.completions.create(**kw)
            except Exception as e:
                if "reasoning_effort" not in str(e):
                    raise
                kw.pop("reasoning_effort"); r = await llm._az.chat.completions.create(**kw)
            reply = (r.choices[0].message.content or "").strip()[:20]
            note = "" if own else " (using the mini deployment)"
            lines.append(f"✅ Paid {label}: replied '{esc(reply)}'{note}")
        except Exception as e:
            ok = False
            lines.append(f"❌ Paid {label}: {esc(type(e).__name__)}: {esc(str(e)[:200])}")
    free = []
    for rc in yaml.safe_load(MODELS_FILE.read_text())["roles"]:
        for m in load_role(rc).free:
            if m not in free:
                free.append(m)
    for m in free:
        if not llm._or:
            lines.append("⚪ OpenRouter: not configured"); break
        try:
            r = await llm._or.chat.completions.create(model=m, messages=msgs, max_tokens=200)
            lines.append(f"✅ {esc(m)}: '{esc((r.choices[0].message.content or '').strip()[:20])}'")
        except Exception as e:
            lines.append(f"⚠️ {esc(m)}: {esc(str(e)[:120])}")
    report = "🔌 <b>Model check</b>\n" + "\n".join(lines)
    print(report)
    try:
        Telegram().send(report)
    except Exception:
        pass
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=env("TB_LOG", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    for noisy in ("httpx", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    ap = argparse.ArgumentParser(prog="agents")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("idea"); a.add_argument("title"); a.add_argument("--notes", default="")
    sub.add_parser("status")
    sub.add_parser("check")
    sub.add_parser("inbox")
    w = sub.add_parser("write"); w.add_argument("items", nargs="+"); w.add_argument("--no-pr", action="store_true")
    w.add_argument("--no-build", action="store_true")
    rw = sub.add_parser("rewrite"); rw.add_argument("ids", nargs="+")
    e = sub.add_parser("event"); e.add_argument("payload")
    f = sub.add_parser("finalize"); f.add_argument("--pr", type=int, required=True); f.add_argument("--merged", default="true")
    args = ap.parse_args(argv)

    if args.cmd == "idea":
        for topic, dups in add_ideas([{"title": args.title, "notes": args.notes}], "cli"):
            print(f"stored {topic['id']}: {topic['title']}" + "".join(f"\n  similar: {d}" for d in dups))
    elif args.cmd == "status":
        print(Tracker().summary())
    elif args.cmd == "check":
        return asyncio.run(check_models())
    elif args.cmd == "inbox":
        print(f"added {len(asyncio.run(process_inbox()))} idea(s) from ops/ideas.txt")
    elif args.cmd == "write":
        ids = [i.upper() for i in args.items if ID_RE.match(i)]
        titles = [i for i in args.items if not ID_RE.match(i)]
        if titles:
            ids += [t["id"] for t, _ in add_ideas([{"title": x} for x in titles], "cli", status="queued")]
        posts = asyncio.run(run_write(ids, open_pr=not args.no_pr, build=not args.no_build))
        print(Head.summary(posts))
        return 0 if posts and all(p.ok for p in posts) else 1
    elif args.cmd == "rewrite":
        posts = asyncio.run(run_write([i.upper() for i in args.ids], rewrite=True))
        print(Head.summary(posts))
        return 0 if posts and all(p.ok for p in posts) else 1
    elif args.cmd == "event":
        with open(args.payload) as fh:
            asyncio.run(handle_event(json.load(fh)))
    elif args.cmd == "finalize":
        finalize(args.pr, args.merged.lower() == "true")
    return 0


if __name__ == "__main__":
    sys.exit(main())
