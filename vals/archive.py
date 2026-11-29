"""Archive the Vals AI misalignment incidents.

Raw pages are stored byte-for-byte under snapshots/<UTC time>/ with a SHA256SUMS file
(`sha256sum -c` compatible). incidents.json is derived from the newest snapshot only.

usage: python3 vals/archive.py fetch   # new snapshot if any record or report text changed
       python3 vals/archive.py check   # hashes, append-only history, derivation is reproducible
"""

import hashlib
import html
import json
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SNAPSHOTS = ROOT / "snapshots"
RECORDS = ROOT / "incidents.json"
BASE = "https://www.vals.ai/incidents"
USER_AGENT = "Mozilla/5.0 (compatible; snapshot-archiver/1.0)"


def get(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        meta = {
            "url": url,
            "status": response.status,
            "etag": response.headers.get("ETag"),
            "last_modified": response.headers.get("Last-Modified"),
        }
        return response.read(), meta


def decode(value):
    """Astro island props encode each value as [0, plain-or-object] or [1, array]; a bare [0] is undefined."""
    if isinstance(value, dict):
        return {k: decode(v) for k, v in value.items()}
    if value == [0]:
        return None
    kind, inner = value
    if kind == 0:
        return decode(inner) if isinstance(inner, dict) else inner
    if kind == 1:
        return [decode(v) for v in inner]
    raise ValueError(f"unsupported Astro prop type {kind}")


def index_records(page):
    text = page.decode("utf-8")
    island = re.search(r"<astro-island[^>]*IncidentIndex[^>]*>", text)
    props = island and re.search(r' props="([^"]*)"', island.group(0))
    if not props:
        raise ValueError("IncidentIndex island not found; page layout changed")
    return decode(json.loads(html.unescape(props.group(1))))["incidents"]


class MainText(HTMLParser):
    SKIP = {"script", "style", "svg", "noscript", "template"}
    BLOCK = {"p", "h1", "h2", "h3", "h4", "h5", "li", "div", "section", "pre", "blockquote", "tr", "br", "dt", "dd"}

    def __init__(self):
        super().__init__()
        self.main = self.skip = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        self.main += tag == "main"
        self.skip += tag in self.SKIP
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        self.main -= tag == "main"
        self.skip -= tag in self.SKIP
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.main and not self.skip:
            self.parts.append(data)


def report_text(page):
    parser = MainText()
    parser.feed(page.decode("utf-8"))
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    text = "\n".join(line for line in lines if line)
    if not text:
        raise ValueError("no <main> text; page layout changed")
    return text


def slug(record):
    return record["id"].lower()


def derive(index_page, detail_page):
    return [{"record": r, "report": report_text(detail_page(slug(r)))} for r in index_records(index_page)]


def render(snapshot_name, incidents):
    return json.dumps({"snapshot": snapshot_name, "incidents": incidents}, ensure_ascii=False, indent=1) + "\n"


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fetch():
    index, index_meta = get(BASE)
    pages = {"index.html": (index, index_meta)}
    for record in index_records(index):
        pages[f"{slug(record)}.html"] = get(f"{BASE}/{slug(record)}")
    incidents = derive(index, lambda s: pages[f"{s}.html"][0])

    if RECORDS.exists() and json.loads(RECORDS.read_text("utf-8"))["incidents"] == incidents:
        print("unchanged")
        return

    now = datetime.now(timezone.utc)
    snapshot = SNAPSHOTS / now.strftime("%Y-%m-%dT%H%M%SZ")
    snapshot.mkdir(parents=True)
    for name, (body, _) in pages.items():
        (snapshot / name).write_bytes(body)
    meta = {"fetched_at": now.isoformat(timespec="seconds"), "pages": {n: m for n, (_, m) in pages.items()}}
    (snapshot / "meta.json").write_text(json.dumps(meta, indent=1) + "\n", "utf-8")
    sums = "".join(f"{sha256(p)}  {p.name}\n" for p in sorted(snapshot.iterdir()))
    (snapshot / "SHA256SUMS").write_text(sums, "utf-8")
    RECORDS.write_text(render(snapshot.name, incidents), "utf-8")
    print(f"snapshot {snapshot.name}: {len(incidents)} incidents")


def check():
    failures = []
    snapshots = sorted(p for p in SNAPSHOTS.iterdir() if p.is_dir())
    for snapshot in snapshots:
        listed = {}
        for line in (snapshot / "SHA256SUMS").read_text("utf-8").splitlines():
            digest, name = line.split("  ", 1)
            listed[name] = digest
        present = {p.name for p in snapshot.iterdir()} - {"SHA256SUMS"}
        if present != set(listed):
            failures.append(f"{snapshot.name}: files not covered by SHA256SUMS: {sorted(present ^ set(listed))}")
        failures += [f"{snapshot.name}/{n}: hash mismatch" for n, d in listed.items() if n in present and sha256(snapshot / n) != d]

    rewritten = subprocess.run(
        ["git", "log", "--diff-filter=a", "--name-only", "--format=", "--", str(SNAPSHOTS)],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.split()
    failures += [f"{p}: snapshot modified, deleted or renamed in git history" for p in sorted(set(rewritten))]

    document = json.loads(RECORDS.read_text("utf-8"))
    if document["snapshot"] != snapshots[-1].name:
        failures.append(f"incidents.json derives from {document['snapshot']}, newest snapshot is {snapshots[-1].name}")
    source = SNAPSHOTS / document["snapshot"]
    rederived = render(source.name, derive((source / "index.html").read_bytes(), lambda s: (source / f"{s}.html").read_bytes()))
    if RECORDS.read_text("utf-8") != rederived:
        failures.append("incidents.json differs from a fresh derivation of its snapshot")

    if failures:
        sys.exit("\n".join(failures))
    print(f"ok: {len(snapshots)} snapshots, {len(document['incidents'])} incidents")


if __name__ == "__main__":
    command = {"fetch": fetch, "check": check}.get(sys.argv[1] if len(sys.argv) == 2 else "")
    command() if command else sys.exit(__doc__)
