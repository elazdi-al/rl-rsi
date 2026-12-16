"""Grade frozen screen artifacts as they arrive. Run when both CPU lanes are free."""
from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import time

from sessions import GROUP,visit
from study import BASE,IMAGE,execute
from screen import REVISIONS


def main():
    image = subprocess.check_output(["docker","image","inspect",IMAGE,"--format","{{.Id}}"],text=True).strip()
    pool = ThreadPoolExecutor(2)
    busy = {}
    errors = 0
    stop = time.monotonic()+4500
    try:
        while time.monotonic()<stop:
            for lane,(future,tag) in list(busy.items()):
                if future.done():
                    if not future.result():
                        errors += 1
                    del busy[lane]
            if errors>=2:
                raise RuntimeError("Inspect failed cells")
            visit()
            rows = json.loads((GROUP/"manifest.json").read_text())
            for lane in ("0-3","4-7"):
                if lane in busy:
                    continue
                # Prioritize full certificates and the aligned observer over the
                # differently sampled upstream comparison.
                def pending():
                    for mode in ("full","observe","original"):
                        for row in rows:
                            if any(tag==row["tag"] for _,tag in busy.values()):
                                continue
                            cell = GROUP/row["tag"]
                            if (cell/mode/"status.json").exists():
                                continue
                            if mode=="observe" and not (cell/"full/run-archive.json").exists():
                                continue
                            yield (row,mode)
                job = next(pending(),None)
                if job:
                    row,mode = job
                    busy[lane] = (pool.submit(execute,"screen",row,lane,mode,image),row["tag"])
            if not busy and all((BASE/"endpoints"/label/"elapsed.json").exists() for label in REVISIONS):
                return
            time.sleep(3 if busy else 10)
        raise TimeoutError("check for any outstanding sessions")
    finally:
        pool.shutdown()


if __name__=="__main__":
    main()
