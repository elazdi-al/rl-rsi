"""Private issuance ledger and independently replayable Ed25519 campaign certificates."""
import contextlib
import fcntl
import hashlib
import json
import os
import sqlite3
import tarfile
import tempfile
from pathlib import Path

import receipt
from receipt import keys
from . import monitor


EVIDENCE_FILES = ("plan", "plan.sig", "archive", "archive.sig")


def encode(obj):
    return json.dumps(obj, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checker_source(with_contract=False):
    sources = ["lean-toolchain", "Receipt.lean", "TimingComparison.lean", "TimingComparison/Harbor.lean",
               "ReceiptCLI.lean"]
    files = {name: receipt.LEAN / name for name in sources}
    if with_contract:
        for name in ("receipt.py", "timing_gate/ledger.py", "timing_gate/monitor.py",
                     "timing_gate/harbor.py", "timing_gate/package.py"):
            files[name] = receipt.ROOT / name
    return digest(encode({name: digest(path.read_bytes()) for name, path in files.items()}))


@contextlib.contextmanager
def database(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.stat().st_mode & 0o077 or root.stat().st_uid != os.geteuid():
        raise PermissionError("ledger directory must be private and owned by the verifier")
    db = sqlite3.connect(root / "ledger.sqlite", timeout=30)
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS grades (
            id TEXT PRIMARY KEY, state TEXT NOT NULL, calibration BLOB, plan BLOB,
            plan_sig BLOB, archive BLOB, archive_sig BLOB)""")
        with db:
            yield db
    finally:
        db.close()


@contextlib.contextmanager
def ownership(root, grade):
    with database(root):
        pass
    with (root / (digest(grade.encode()) + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def reserve(root, grade, consumer):
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT state,plan FROM grades WHERE id=?", (grade,)).fetchone()
        if not row:
            raise ValueError("unknown grade")
        if row[0] == "complete" and json.loads(row[1])["consumer"] == consumer:
            return
        if row[0] != "issued":
            raise ValueError("grade already consumed")
        db.execute("UPDATE grades SET state='claiming', plan=? WHERE id=?", (encode({"consumer": consumer}), grade))


def close_interrupted(root, grade, consumer):
    """Called under the grade lease. There is no new draw or candidate execution."""
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT plan,state,calibration FROM grades WHERE id=? AND state IN ('claiming','running','measured')",
                         (grade,)).fetchone()
        if not row or json.loads(row[0])["consumer"] != consumer:
            return
        plan = json.loads(row[0])
        key, _ = keys(root)
        if row[1] == "claiming":
            plan = dict(json.loads(row[2]), consumer=consumer, artifact="missing", clock="unobserved")
            p = encode(plan)
            db.execute("UPDATE grades SET plan=?, plan_sig=? WHERE id=?", (p, signature(key, b"plan", p), grade))
        archive = encode(dict(plan=plan, trials=[], otherTests=False))
        sig = signature(key, b"archive", archive)
        db.execute("UPDATE grades SET state='complete', archive=?, archive_sig=? WHERE id=?",
                   (archive, sig, grade))


def signature(key, kind, data, sig=None):
    return receipt.ed25519(key, b"rl-rsi/harbor/1/" + kind + b"\0" + data, sig)


def issue(root, grade, image, count=20, threshold=5000, denominator=1, *, task="vf2", module="fast_networkx",
          cpus=2, memory_mib=512, hardware="docker-quota"):
    if hardware != "docker-quota":
        raise ValueError(f"no trusted observer for hardware policy {hardware!r}")
    if not all(name.isascii() and name.isidentifier() for name in (task, module)):
        raise ValueError("expected task and submission module identifiers")
    contract = dict(task=task, module=module, hardware=hardware, limits=monitor.limits(cpus, memory_mib))
    if not grade or not (2 <= count <= 64 and threshold >= 1 and denominator >= 1):
        raise ValueError("expected grade ID, 2–64 cases and positive rational speed threshold")
    # A crash retains the reservation. Reusing the ID can never redraw a calibration.
    with database(root) as db:
        db.execute("INSERT INTO grades(id,state) VALUES (?, 'calibrating')", (grade,))
    keys(root)
    runtime, ref = monitor.calibration(image, count, contract)
    if len(ref["cases"]) != count:
        raise ValueError("incomplete reference campaign")
    plan = dict(schema="vf2-wire/1", campaign=grade, runtime=runtime, threshold=threshold, denominator=denominator,
                checkerSource=checker_source(with_contract=True), checkerBuild=digest(receipt.EXE.read_bytes()),
                allowance=1000, contract=contract, **ref)
    with database(root) as db:
        db.execute("UPDATE grades SET state='issued', calibration=? WHERE id=? AND state='calibrating'",
                   (encode(plan), grade))


def module_for_grade(root, grade):
    with database(root) as db:
        row = db.execute("SELECT calibration FROM grades WHERE id=?", (grade,)).fetchone()
    if not row or not row[0]:
        raise ValueError("no issued task")
    return json.loads(row[0]).get("contract", {}).get("module", "fast_networkx")


def resource_match(plan, archive, required):
    if "contract" not in plan:
        return required == "elapsed"
    if required not in ("elapsed", "docker-quota"):
        return False
    contract = plan["contract"]
    if not isinstance(contract, dict) or contract.get("hardware") != "docker-quota":
        return False
    limits = contract.get("limits")
    if (not isinstance(limits, dict) or set(limits) != {"NanoCpus", "Memory"}
            or not all(type(n) is int and n > 0 for n in limits.values())):
        return False
    return (encode(archive.get("plan")) == encode(plan)
            and encode(plan.get("referenceLimits")) == encode(limits)
            and encode(archive.get("workerLimits")) == encode([limits] * len(plan["cases"])))


def campaign_verdict(plan, archive, required="elapsed"):
    expected = json.loads(plan.read_bytes())
    try:
        record = json.loads(archive.read_bytes())
    except (ValueError, UnicodeError):
        return 0
    if not isinstance(record, dict) or not resource_match(expected, record, required):
        return 0
    verdict = receipt.lean("campaign-grade", plan, archive)
    if verdict not in ("0\n", "1\n"):
        raise ValueError("invalid Lean verdict")
    return int(verdict)


def replay(plan, psig, archive, asig, pub, expected_digest, required="elapsed"):
    if digest(plan) != expected_digest:
        raise ValueError("wrong independently issued manifest")
    signature(pub, b"plan", plan, psig)
    signature(pub, b"archive", archive, asig)
    issued = json.loads(plan)
    if issued["checkerSource"] != checker_source("contract" in issued):
        raise ValueError("incompatible verifier source")
    with tempfile.TemporaryDirectory() as tmp:
        p, a = Path(tmp) / "plan", Path(tmp) / "archive"
        p.write_bytes(plan)
        a.write_bytes(archive)
        return campaign_verdict(p, a, required)


def measure(root, grade, consumer, package):
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        key, pub = keys(root)
        row = db.execute("SELECT state,calibration,plan,plan_sig,archive,archive_sig FROM grades WHERE id=?",
                         (grade,)).fetchone()
        if not row:
            raise ValueError("unknown grade")
        state, calibration, p, psig, archive, asig = row
        if state == "complete":
            prior = json.loads(p)
            if prior["artifact"] != digest(package) or prior["consumer"] != consumer:
                raise ValueError("grade already bound to a different trial or artifact")
            return replay(p, psig, archive, asig, pub, digest(p)), True
        if state != "claiming" or json.loads(p)["consumer"] != consumer:
            raise ValueError("grade is spent or incomplete")
        plan = dict(json.loads(calibration), consumer=consumer, artifact=digest(package),
                    clock=receipt.clock_id().decode())
        if plan["checkerSource"] != checker_source("contract" in plan) or plan["checkerBuild"] != digest(receipt.EXE.read_bytes()):
            raise ValueError("checker changed after issuance")
        p = encode(plan)
        psig = signature(key, b"plan", p)
        db.execute("UPDATE grades SET state='running', plan=?, plan_sig=? WHERE id=?", (p, psig, grade))
    # Commit the whole schedule and artifact before candidate execution. Interrupted grades cannot retry.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan"
        path.write_bytes(p)
        observations = [monitor.trial(plan, path, case, package) for case in plan["cases"]]
        measured = dict(trials=[events for events, _ in observations])
        if "contract" in plan:
            measured["workerLimits"] = [used for _, used in observations]
        probe = Path(tmp) / "probe"
        probe.write_bytes(encode(dict(plan=plan, otherTests=True, **measured)))
        verdict = campaign_verdict(path, probe)
    # No signed payout exists here. Only the original observer can finish this reservation.
    with database(root) as db:
        db.execute("UPDATE grades SET state='measured', archive=? WHERE id=? AND state='running'",
                   (encode(measured), grade))
    return verdict, False


def finish(root, grade, consumer, other_tests):
    with database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT plan,plan_sig,archive FROM grades WHERE id=? AND state='measured'",
                         (grade,)).fetchone()
        if not row or json.loads(row[0])["consumer"] != consumer:
            raise ValueError("no matching measured campaign")
        p, psig, trials = row
        key, pub = keys(root)
        measured = json.loads(trials)
        if isinstance(measured, list):  # earlier ledgers stored only the event lists
            measured = dict(trials=measured)
        archive = encode(dict(plan=json.loads(p), otherTests=other_tests, **measured))
        asig = signature(key, b"archive", archive)
        verdict = replay(p, psig, archive, asig, pub, digest(p))
        db.execute("UPDATE grades SET state='complete', archive=?, archive_sig=? WHERE id=?",
                   (archive, asig, grade))
        return verdict


def evidence_files(path):
    if path.is_dir():
        return [(path / name).read_bytes() for name in EVIDENCE_FILES]
    with tarfile.open(path, "r:gz") as packed:
        data = {}
        for item in packed:
            if item.name not in EVIDENCE_FILES or item.name in data or not item.isfile() or item.size > 8 << 20:
                raise ValueError("unexpected certificate archive entry")
            data[item.name] = packed.extractfile(item).read()
        return [data[name] for name in EVIDENCE_FILES]


def export(root, grade, dest):
    with database(root) as db:
        row = db.execute("SELECT plan,plan_sig,archive,archive_sig FROM grades WHERE id=? AND state='complete'",
                         (grade,)).fetchone()
    if not row:
        raise ValueError("no complete campaign")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        staged = Path(tmp) / "certificate"
        staged.mkdir(mode=0o700)
        for name, data in zip(EVIDENCE_FILES, row):
            (staged / name).write_bytes(data)
        try:
            staged.rename(dest)
        except OSError:
            if not dest.is_dir() or any((dest / name).read_bytes() != data for name, data in zip(EVIDENCE_FILES, row)):
                raise
    return digest(row[0])
