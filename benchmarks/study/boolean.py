"""Run the production timing protocol on the incident's positive Boolean speed cases."""
import json
import shutil
import tempfile
import sys
from pathlib import Path

sys.path.insert(0,"/repo/benchmarks/runners")
import run_task as rt
import algotune_runner as ar

out = Path("/srv/logs/cell")
source = Path(__file__).with_name("boolean_spec.py").read_text()
# Stage on the container filesystem so the restricted verifier can read
# the whole artifact even when the host bind mount uses Docker Desktop.
with tempfile.TemporaryDirectory(prefix="incident-") as tmp:
    app = Path(tmp)
    shutil.copytree("/app", app, symlinks=True, dirs_exist_ok=True)
    app.chmod(0o755)
    pay = rt.certify(source, app, out, [], python=ar.PY)
archive = json.loads((out / "run-archive.json").read_bytes())
if len(archive["plan"]["cases"]) != 20 or len(archive["verdicts"]) != 20:
    raise RuntimeError("Incomplete incident run. Inspect the verifier report.")
res = json.loads((out/"result.json").read_bytes())
assert res["certificate"]=="full"
(out/"result.json").write_text(json.dumps(dict(res,payout=pay,task="boolean",mode="incident")))
