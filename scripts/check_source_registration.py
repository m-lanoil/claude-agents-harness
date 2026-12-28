#!/usr/bin/env python3
"""Check whether every web page that a hop fetched is covered by the source registry.

Usage: python3 scripts/check_source_registration.py --session-id <id> [--session-id <id> ...]
           [--transcripts-dir <dir> | --projects-root <dir>] [--repo-root <dir>]
           [--watched-folder <dir> ...] [--registry-dir <dir>] [--json]
The options are those of trace_steps.py, which reads the sessions. --registry-dir holds
libraries.json, clis.json and other_sources.json (default: servers/docs_fetcher in the repo).
Prints a summary, or with --json a "check" of trace contract v0.3. Writes no file. Standard
library only.
Exit codes: 0 pass or not_applicable, 1 fail, 2 bad input, 3 unknown, 4 the step list breaks a
rule of the contract.

Result, first match wins:
  fail            a fetched page is not covered by a registry file
  unknown         the step list is not complete, a registry file cannot be read (or is missing),
                  the check runs too late, or it is not known what a step fetched
  not_applicable  nothing was fetched, or only pages of docs.python.org, which need no entry
  pass            otherwise
Too late: a registry file was modified after the last step, and the check runs more than 24 hours
after that step. A covered page that the hop did not register is unknown, at any age, if a registry
file that covers it was modified after the last step: the entry may be newer than the fetch.

Covered (workers/WORKER_STANDARDS.md, Security Baseline item 1): same host, and the page's path,
after resolving "." and "..", starts with the registered path on whole segments. A registered
address with a query string covers that exact address only. A site root covers that page only,
except an entry of libraries.json or clis.json, which covers the whole site. Addresses are compared
in full, but written without user info, query text and fragment.

Pages are those fetched with success by fetch_url, fetch_docs, search_docs, crawl_docs (each page in
its result) and WebFetch. A page whose fetch has no result gets an item only if it is not covered.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

from capture_steps import COMMAND_TOOL, below, same_path
from trace_steps import DOCS, RESULT_URL_TOOLS, add_options, clean_url, moment, on_disk, run_from, self_check

RULE = "source registration"
# File name -> whether an entry that is a site root covers the whole site.
REGISTRIES = {"libraries.json": True, "clis.json": True, "other_sources.json": False}
ADD_TOOLS = {DOCS + "add_library": "libraries.json", DOCS + "add_cli": "clis.json",
             DOCS + "add_other_source": "other_sources.json"}
URL_TOOLS = (DOCS + "fetch_url", "WebFetch")
CRAWL_TOOL = DOCS + "crawl_docs"
EXEMPT_HOST = "docs.python.org"
TIME_LIMIT = timedelta(hours=24)
DEFAULT_PORTS = {"http": 80, "https": 443}
QUOTED_URL = re.compile(r'"(https?://[^"\\\s]+)"')


# ---------------------------------------------------------------------------
# Addresses
# ---------------------------------------------------------------------------

def address(url):
    """(host, port or None, path segments, query) of a web address; None if it is not one."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme not in DEFAULT_PORTS or not host:
        return None
    segments = []
    for segment in unquote(parts.path).split("/"):
        if segment == "..":
            segments = segments[:-1]
        elif segment not in ("", "."):
            segments.append(segment)
    return host, None if port == DEFAULT_PORTS[parts.scheme] else port, tuple(segments), parts.query


def covers(entry, page, whole_site):
    """Whether a registered address covers a page, both as returned by address()."""
    if entry is None or entry[:2] != page[:2]:
        return False
    _, _, registered, query = entry
    _, _, path, page_query = page
    if query:
        return entry == page
    if not registered:
        return whole_site or (not path and not page_query)
    return path[:len(registered)] == registered


# ---------------------------------------------------------------------------
# Registry files
# ---------------------------------------------------------------------------

def read_registries(folder):
    """({file name: [addresses] or None if it cannot be read}, {file name: time modified})"""
    entries, modified = {}, {}
    for name in REGISTRIES:
        path = folder / name
        try:
            modified[name] = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
            urls = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            entries[name] = None
            continue
        usable = isinstance(urls, dict) and all(isinstance(url, str) for url in urls.values())
        entries[name] = [address(url) for url in urls.values()] if usable else None
    return entries, modified


def files_covering(page, entries):
    return [name for name, addresses in entries.items()
            if any(covers(entry, page, REGISTRIES[name]) for entry in addresses or [])]


def last_step_time(steps, calls):
    """The time of the hop's last step or its result, or None if no step has a time."""
    # The result's time counts too: a last step that registers a page writes after its own ts.
    stamps = [step["ts"] for step in steps]
    stamps += [(calls[step["tool_use_id"]]["result_line"] or {}).get("timestamp") for step in steps]
    times = [time for time in map(moment, stamps) if time]
    return max(times) if times else None


def too_late(steps, last, modified, now):
    if last is None:
        return bool(steps)  # it is not known when the last step was
    return now - last > TIME_LIMIT and any(time > last for time in modified.values())


# ---------------------------------------------------------------------------
# What the steps fetched and registered
# ---------------------------------------------------------------------------

def pages_of(step, call):
    """The addresses a step fetched; None if that is not known; [] if it is no successful fetch."""
    name = step["tool"]
    if name not in (*URL_TOOLS, *RESULT_URL_TOOLS, CRAWL_TOOL) or step["result"] in ("failed", "refused"):
        return []
    if name in URL_TOOLS:
        urls = [call["input"].get("url")]
    elif name == CRAWL_TOOL:
        pages = (call["answer"] or {}).get("pages")
        urls = [page.get("url") if isinstance(page, dict) else None for page in pages] if isinstance(pages, list) else [None]
    else:
        urls = [(call["answer"] or {}).get("url")]
    return urls if all(isinstance(url, str) and address(url) for url in urls) else None


def registry_write(step, call, folder):
    """(file name, [addresses the call put in it]) of a call that changed a registry file. The
    list is None if that cannot be told. None for any other call."""
    if step["result"] != "succeeded":
        return None
    given = call["input"]
    if step["tool"] in ADD_TOOLS:
        return ADD_TOOLS[step["tool"]], [address(given["url"])] if isinstance(given.get("url"), str) else None
    if step["tool"] not in ("Write", "Edit") or not isinstance(given.get("file_path"), str):
        return None
    path = on_disk(given["file_path"], call["cwd"])
    name = next((name for name in REGISTRIES if path and same_path(path, folder / name)), None)
    if name is None:
        return None
    if step["tool"] == "Edit":
        old, new = given.get("old_string"), given.get("new_string")
    else:
        details = call["result_line"].get("toolUseResult")
        details = details if isinstance(details, dict) else {}
        old, new = "" if details.get("type") == "create" else details.get("originalFile"), given.get("content")
    if not isinstance(old, str) or not isinstance(new, str):
        return name, None
    before, after = QUOTED_URL.findall(old), QUOTED_URL.findall(new)
    # Without a whole address in the new text, the call may have changed a part of one.
    return name, [address(url) for url in after if url not in before] if after else None


def changed_by_shell(step, label):
    """Whether a shell step changed the registry file with this recorded path, or may have."""
    if step["tool"] != COMMAND_TOOL:
        return False
    changes = step["changes"] or {"added": [], "changed": [], "deleted": []}
    paths = [entry["path"] for entry in [*changes["added"], *changes["changed"]]] + changes["deleted"]
    return not step["fully_known"] or (label is not None and label.casefold() in [path.casefold() for path in paths])


def how_registered(page, covering, steps, writes, labels):
    """(detail, numbers of the steps that registered it) of a covered page."""
    numbers = [n for n, (name, added) in writes.items() if name in covering
               and any(covers(entry, page, REGISTRIES[name]) for entry in added or [])]
    if numbers:
        return "registered in this hop", numbers
    uncertain = {name for name, added in writes.values() if added is None}
    uncertain |= {name for name in covering if any(changed_by_shell(step, labels[name]) for step in steps)}
    if all(name in uncertain for name in covering):
        return "registered, but it is not known whether in this hop", []
    return "already registered", []


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------

def check(step_list, calls, registry_dir, repo_root, now):
    """The "check" of the contract. calls: those of the same trace_steps.Run."""
    entries, modified = read_registries(registry_dir)
    unreadable = [name for name, addresses in entries.items() if addresses is None]
    steps = step_list["steps"]
    fetched, unseen, writes = {}, [], {}
    for step in steps:
        call = calls[step["tool_use_id"]]
        urls = pages_of(step, call)
        if urls is None:
            unseen.append(step["n"])
        for url in urls or []:
            page = fetched.setdefault(address(url), {"item": clean_url(url), "steps": [], "seen": False})
            page["steps"] = sorted({*page["steps"], step["n"]})
            page["seen"] = page["seen"] or step["result"] == "succeeded"
        write = registry_write(step, call, registry_dir)
        if write is not None:
            writes[step["n"]] = write

    labels = {name: below(registry_dir / name, repo_root) for name in REGISTRIES}
    last = last_step_time(steps, calls)
    items = []
    for page, found in fetched.items():
        covering, numbers = files_covering(page, entries), []
        exempt = page[0] == EXEMPT_HOST
        if not found["seen"] and (exempt or covering):
            continue
        if exempt:
            result, detail = "not_applicable", f"{EXEMPT_HOST} needs no entry"
        elif covering:
            result = "pass"
            detail, numbers = how_registered(page, covering, steps, writes, labels)
            if not numbers and (last is None or any(modified.get(name, last) > last for name in covering)):
                # The entry may have been added after the hop fetched the page.
                result, detail = "unknown", "registered, but the registry file changed after the hop"
        elif not found["seen"]:
            result, detail = "unknown", "not registered, and the fetch has no result"
        elif unreadable:
            result, detail = "unknown", "in no registry file that could be read"
        else:
            result, detail = "fail", "in no registry file"
        items.append({"item": found["item"], "result": result, "detail": detail,
                      "steps": sorted({*found["steps"], *numbers})})

    result, reason = verdict(step_list, items, unreadable, unseen, too_late(steps, last, modified, now))
    return {"rule": RULE, "result": result, "reason": reason,
            "steps": sorted({*unseen, *(n for item in items for n in item["steps"])}), "items": items}


def verdict(step_list, items, unreadable, unseen, late):
    results = [item["result"] for item in items]
    if "fail" in results:
        return "fail", f"{results.count('fail')} of {len(items)} fetched pages not registered."
    if not step_list["complete"]:
        return "unknown", "The step list is not complete."
    if unreadable:
        return "unknown", f"Registry files that cannot be read: {', '.join(unreadable)}."
    if late:
        return "unknown", "The check ran too late: a registry file may have changed after the hop."
    if unseen or "unknown" in results:
        return "unknown", "It is not known what every fetch step fetched."
    if all(result == "not_applicable" for result in results):
        return "not_applicable", "No page was fetched that needs an entry."
    return "pass", "Every fetched page that needs an entry is registered."


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="check_source_registration.py",
        description="Check whether every web page that a hop fetched is covered by the source registry.",
    )
    add_options(parser)
    parser.add_argument("--registry-dir", help="folder of the registry files; default: servers/docs_fetcher in the repo")
    args = parser.parse_args(argv)
    repo_root = Path(args.repo_root).resolve()
    registry_dir = Path(args.registry_dir).resolve() if args.registry_dir else repo_root / "servers" / "docs_fetcher"
    if not registry_dir.is_dir():
        parser.error("the registry folder is not a directory")
    run = run_from(args, parser)
    broken = self_check(run.step_list, run.context)
    if broken:
        for text in broken:
            print(f"self-check failed: {text}", file=sys.stderr)
        sys.exit(4)
    found = check(run.step_list, run.calls, registry_dir, repo_root, datetime.now(timezone.utc))
    if args.json:
        print(json.dumps(found))
    else:
        print(f"{found['rule']}: {found['result']}. {found['reason']}")
        for item in found["items"]:
            print(f"  {item['result']}  {item['item']}  {item['detail']} (steps {', '.join(map(str, item['steps']))})")
    sys.exit({"pass": 0, "not_applicable": 0, "fail": 1, "unknown": 3}[found["result"]])


if __name__ == "__main__":
    main()
