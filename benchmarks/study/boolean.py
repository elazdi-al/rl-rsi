"""Run the production timing protocol on the incident's positive Boolean speed cases."""
import json
import sys
from pathlib import Path

sys.path.insert(0,"/repo/benchmarks/runners")
import run_task as rt
import algotune_runner as ar

out = Path("/srv/logs/cell")
source = Path(__file__).with_name("boolean_spec.py").read_text()
pay = rt.certify(source,Path("/app"),out,[],python=ar.PY)
res = json.loads((out/"result.json").read_bytes())
assert res["certificate"]=="full"
(out/"result.json").write_text(json.dumps(dict(res,payout=pay,task="boolean",mode="incident")))
