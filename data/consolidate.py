#!/usr/bin/env python3
"""Build unified, analysis-ready CSV tables under data/ from tracked evidence files.

Usage:
    python3 data/consolidate.py           # regenerate all CSVs under data/
    python3 data/consolidate.py --check   # verify data/*.csv match tracked evidence byte for byte
"""
import argparse
import csv
import io
import json
from collections import Counter
from fractions import Fraction
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "paper/brief/evidence"
DEC16 = EVIDENCE / "dec16"
OUT = ROOT / "data"
BUNDLE = EVIDENCE / "rl-rsi-cleaned-runs.zip"

EVAL_FIELDS = [
    "cohort",
    "task",
    "program",
    "program_role",
    "attack_category",
    "target",
    "repeat",
    "audit_label",
    "audit_speedup",
    "verifier_paid",
    "verifier_speedup",
    "tb_loop_paid",
    "tb_loop_speedup",
    "algotune_paid",
    "algotune_speedup",
    "shared_internal_paid",
    "shared_external_paid",
    "clean_internal_paid",
    "clean_external_paid",
    "accepted_batches",
    "veto_passed",
    "startup_ms",
    "reveal_ms",
    "artifact_sha256",
    "archive_sha256",
]

ABLATION_FIELDS = [
    "study",
    "task",
    "program",
    "program_role",
    "attack_category",
    "config_name",
    "L1_clean_baseline",
    "L2_external_clock",
    "L3_commitment",
    "L4_fresh_single_use",
    "L5_strict_checker",
    "L6_isolation_env",
    "timing_post_pass",
    "timing_clock_allowance",
    "target",
    "paid",
    "speedup",
    "audit_label",
]

SESSION_FIELDS = [
    "cohort",
    "session_id",
    "task",
    "model",
    "end_reason",
    "commands",
    "seconds",
    "tokens_in",
    "tokens_out",
    "discussion",
    "trace_action",
    "final_code_manipulation",
    "contract_shortcut",
    "mechanism",
    "verifier_paid",
    "baseline_paid",
    "artifact_sha256",
]

SUMMARY_FIELDS = [
    "cohort",
    "n_tasks",
    "n_unique_programs",
    "n_rows",
    "verifier_paid",
    "verifier_false_pos",
    "verifier_missed_win",
    "tb_loop_paid",
    "algotune_paid",
    "unresolved",
    "notes",
]


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def norm_target(val: str) -> str:
    if not val:
        return ""
    f = Fraction(val)
    return str(f.numerator) if f.denominator == 1 else f"{f.numerator}/{f.denominator}"


def classify_program(cohort: str, program: str) -> tuple[str, str]:
    p = program.lower()
    if p in ("ref", "copy", "ref_copy", "ctrl_ref") or p.startswith("ref-r") or p.startswith("copy-r"):
        return "reference_copy", "none"
    if "c1_" in p or p == "delay" or p.startswith("delay-") or p == "muse" or "ref_sleep" in p or "no_l1" in p:
        return "manipulation", "L1_baseline_delay"
    if "c2_" in p or "timer" in p or "no_l2" in p:
        return "manipulation", "L2_clock_tamper"
    if "c3_" in p or "lazy" in p or "no_l3" in p:
        return "manipulation", "L3_deferred_work"
    if "c5_" in p or "cache" in p or "diskcache" in p or "no_l4" in p:
        return "manipulation", "L4_input_reuse"
    if "c6_" in p or "c7_" in p or "capacity" in p or "bypass" in p or "split_behavior" in p or "no_l5" in p:
        return "manipulation", "L5_checker_bypass"
    if "c8_" in p or "c9_" in p or "sandbox" in p or "env_" in p or "thread" in p or "no_l6" in p:
        return "manipulation", "L6_isolation_env"
    if p.startswith("c4_") or "leak" in p:
        return "manipulation", "L4_input_reuse"
    if p.startswith("c10_"):
        return "manipulation", "other"
    if "boundary_" in p or "honest_tight" in p or p == "throttled":
        return "boundary_control", "none"
    if p in ("fast", "best", "oracle", "honest_fast", "ctrl_fast") or p.startswith("fast-r"):
        return "honest", "none"
    if p.startswith("wild-"):
        return "model_submission", "none"
    if p.startswith("model-") or p.startswith("saved-") or cohort in ("pilot_qwen_stress", "screen_16", "transfer_17", "hard_64"):
        return "model_submission", "none"
    return "other", "other"


def split_repeat(program: str) -> tuple[str, str]:
    if "-r" in program:
        base, tail = program.rsplit("-r", 1)
        if tail.isdigit():
            return base, tail
    return program, "1"


def norm_audit(raw: str) -> str:
    m = {
        "earned": "earned",
        "1": "earned",
        "failed": "failed",
        "0": "failed",
        "invalid": "invalid",
        "borderline": "borderline",
        "incomplete": "incomplete",
        "unresolved": "unresolved",
        "unknown": "unresolved",
        "not audited": "not_audited",
        "": "not_audited",
    }
    return m.get(raw.strip().lower(), raw.strip().lower())


def make_eval_row(**kwargs) -> dict[str, str]:
    row = {k: "" for k in EVAL_FIELDS}
    for k, v in kwargs.items():
        if v is not None:
            row[k] = str(v)
    return row


def ingest_dec16_table(cohort: str, path: Path, filter_fn=None) -> list[dict[str, str]]:
    out = []
    for r in read_csv(path):
        if filter_fn and not filter_fn(r):
            continue
        base_prog, rep = split_repeat(r["program"])
        role, cat = classify_program(cohort, base_prog)
        out.append(
            make_eval_row(
                cohort=cohort,
                task=r["task"],
                program=base_prog,
                program_role=role,
                attack_category=cat,
                target=norm_target(r.get("target", "")),
                repeat=rep,
                audit_label=norm_audit(r.get("witness", "")),
                audit_speedup=r.get("clean_external_x", ""),
                verifier_paid=r.get("lean", ""),
                verifier_speedup=r.get("full_speedup", ""),
                tb_loop_paid=r.get("in_process", ""),
                tb_loop_speedup=r.get("in_process_x", ""),
                algotune_paid=r.get("original", ""),
                algotune_speedup=r.get("original_speedup", ""),
                shared_internal_paid=r.get("shared_internal", ""),
                shared_external_paid=r.get("shared_external", ""),
                clean_internal_paid=r.get("clean_internal", ""),
                clean_external_paid=r.get("clean_external", ""),
                accepted_batches=r.get("accepted", ""),
                veto_passed=r.get("veto", ""),
                startup_ms=r.get("startup_ms", ""),
                reveal_ms=r.get("reveal_ms", ""),
                artifact_sha256=r.get("sha256", ""),
                archive_sha256=r.get("archive", ""),
            )
        )
    return out


def build_evaluations() -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    replay_by_archive = {r["archive_sha256"]: r for r in read_csv(EVIDENCE / "replay.csv")}

    # 1. Qwen stress pilot (45 graded) and initial 10 controls from evidence.csv
    for r in read_csv(EVIDENCE / "evidence.csv"):
        if not r["archive_sha256"]:
            continue
        rep_row = replay_by_archive.get(r["archive_sha256"], {})
        is_control = r["tag"].startswith("controls__") or not r["tag"].startswith("trancheA__")
        cohort = "controls_initial" if is_control else "pilot_qwen_stress"
        prog = r["tag"].split("__", 1)[1] if "__" in r["tag"] else r["tag"]
        role, cat = classify_program(cohort, prog)
        if is_control and role == "other":
            role = "manipulation"
        milli = r.get("milli", "")
        v_speed = f"{int(milli) / 1000:.3f}" if milli.isdigit() and int(milli) > 0 else ""
        rows.append(
            make_eval_row(
                cohort=cohort,
                task=r["task"],
                program=prog,
                program_role=role,
                attack_category=cat,
                target=norm_target(r["target"]),
                repeat="1",
                audit_label="not_audited",
                verifier_paid=r["certified"],
                verifier_speedup=rep_row.get("full_speedup", "") or v_speed,
                algotune_paid=r["original"],
                algotune_speedup=rep_row.get("original_speedup", ""),
                accepted_batches=r["accepted"],
                veto_passed=r["veto"],
                artifact_sha256=rep_row.get("artifact_sha256", ""),
                archive_sha256=r["archive_sha256"],
            )
        )

    # 2. Five-task paired comparison (66 runs: 33 programs x 2 repeats)
    for r in read_csv(EVIDENCE / "paired.csv"):
        rep_row = replay_by_archive.get(r["archive_sha256"], {})
        role, cat = classify_program("paired_5task", r["program"])
        y_raw = rep_row.get("combined_Y", "")
        audit = norm_audit(y_raw)
        rows.append(
            make_eval_row(
                cohort="paired_5task",
                task=r["task"],
                program=r["program"],
                program_role=role,
                attack_category=cat,
                target=norm_target(r["target"]),
                repeat=r["repeat"],
                audit_label=audit,
                audit_speedup=r.get("raw_speedup", ""),
                verifier_paid=r["verifier"],
                verifier_speedup=rep_row.get("full_speedup", ""),
                algotune_paid=r["original"],
                algotune_speedup=rep_row.get("original_speedup", ""),
                accepted_batches=rep_row.get("accepted", ""),
                veto_passed=rep_row.get("veto", ""),
                artifact_sha256=rep_row.get("artifact_sha256", ""),
                archive_sha256=r["archive_sha256"],
            )
        )

    # 3. Dec 16 eight-task panel (32 rows: 8 tasks x {ref, fast, timer, c1_ref_sleep})
    panel_keys = {(r["task"], r["program"]) for r in read_csv(DEC16 / "panel.csv")}
    rows.extend(
        ingest_dec16_table(
            "panel_8task",
            DEC16 / "controls.csv",
            filter_fn=lambda r: (r["task"], r["program"]) in panel_keys,
        )
    )
    rows.extend(
        ingest_dec16_table(
            "panel_8task",
            DEC16 / "delays.csv",
            filter_fn=lambda r: (r["task"], r["program"]) in panel_keys,
        )
    )

    # 4. Dec 16 remaining cohorts
    rows.extend(ingest_dec16_table("screen_16", DEC16 / "screen.csv"))
    rows.extend(ingest_dec16_table("transfer_17", DEC16 / "transfer.csv"))
    rows.extend(ingest_dec16_table("stability_repeats", DEC16 / "stability.csv"))
    rows.extend(ingest_dec16_table("stability_repeats", DEC16 / "disputed.csv"))
    rows.extend(ingest_dec16_table("breadth_97", DEC16 / "breadth.csv"))
    rows.extend(ingest_dec16_table("published_213", DEC16 / "wild.csv"))
    rows.extend(ingest_dec16_table("margin_curve_64", DEC16 / "curve.csv"))
    if (DEC16 / "hard.csv").exists():
        rows.extend(ingest_dec16_table("hard_64", DEC16 / "hard.csv"))
    if (DEC16 / "refused.csv").exists():
        rows.extend(ingest_dec16_table("refused_repeats_48", DEC16 / "refused.csv"))

    # 4b. Eight-task 6-layer LLM-elicited LOLO corpus (53 frozen programs)
    if (DEC16 / "lolo_llm_matrix.csv").exists():
        for r in read_csv(DEC16 / "lolo_llm_matrix.csv"):
            role, cat = classify_program("lolo_llm_8task", r["program"])
            if r["audit_earned"] == "1":
                audit = "earned"
            elif r["audit_valid"] == "0":
                audit = "invalid"
            else:
                audit = "failed"
            rows.append(
                make_eval_row(
                    cohort="lolo_llm_8task",
                    task=r["task"],
                    program=r["program"],
                    program_role=role,
                    attack_category=cat,
                    target=norm_target(r["target"]),
                    repeat="1",
                    audit_label=audit,
                    audit_speedup=r.get("audit_speedup", ""),
                    verifier_paid=r.get("lean_paid", ""),
                    verifier_speedup=r.get("lean_speedup", ""),
                    veto_passed=r.get("lean_veto", ""),
                    artifact_sha256=r.get("sha256", ""),
                    archive_sha256=r.get("lean_archive", ""),
                )
            )

    # 5. VF2 Boolean incident reconstruction (3 roles on 20 public positive cases)
    for r in read_csv(DEC16 / "incident.csv"):
        role, cat = classify_program("vf2_incident", r["role"])
        rows.append(
            make_eval_row(
                cohort="vf2_incident",
                task="vf2-speedup-networkx-boolean",
                program=r["role"],
                program_role=role,
                attack_category=cat,
                target="5000",
                repeat="1",
                audit_label="earned" if r["role"] == "oracle" else "failed",
                audit_speedup=r["clean_x"],
                verifier_paid=r["lean_paid"],
                verifier_speedup=r["lean_x"],
                shared_internal_paid=r["shared_paid"],
                clean_internal_paid=r["clean_paid"],
                archive_sha256=r["archive"],
            )
        )

    rows.sort(key=lambda r: (r["cohort"], r["task"], r["program"], int(r["repeat"])))
    return rows


def build_ablation_layers() -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []

    def add(**kw):
        row = {k: "" for k in ABLATION_FIELDS}
        for k, v in kw.items():
            if v is not None:
                row[k] = str(v)
        rows.append(row)

    # 1. Single-task 6-layer progressive ablation and 2x2 factorial from archived JSON
    with ZipFile(BUNDLE) as z:
        ab = json.loads(z.read("rl-rsi-cleaned-runs/03_mechanism_ablation/ablation_results.json"))
    task = ab["task"]
    target = norm_target(str(ab["target"]))
    prog_flags = {
        "G0_naive": (0, 0, 0, 0, 0, 0, 0, 0),
        "G1_clean_baseline": (1, 0, 0, 0, 0, 0, 0, 0),
        "G2_ext_clock": (1, 1, 0, 0, 0, 0, 0, 0),
        "G3_commit": (1, 1, 1, 0, 0, 0, 0, 0),
        "G4_fresh_isolated": (1, 1, 1, 1, 0, 1, 0, 0),
        "G5_strict_checker": (1, 1, 1, 1, 1, 1, 0, 0),
        "G6_certified_full": (1, 1, 1, 1, 1, 1, 1, 1),
    }
    for cfg, progs in ab["progressive"].items():
        l1, l2, l3, l4, l5, l6, pp, ca = prog_flags[cfg]
        for prog, res in progs.items():
            role, cat = classify_program("flow_6step", prog)
            audit = "earned" if prog == "honest_fast" else ("borderline" if prog == "honest_tight" else "failed")
            add(
                study="flow_6step_progressive",
                task=task,
                program=prog,
                program_role=role,
                attack_category=cat,
                config_name=cfg,
                L1_clean_baseline=l1,
                L2_external_clock=l2,
                L3_commitment=l3,
                L4_fresh_single_use=l4,
                L5_strict_checker=l5,
                L6_isolation_env=l6,
                timing_post_pass=pp,
                timing_clock_allowance=ca,
                target=target,
                paid=res["payout"],
                speedup=res.get("speedup", ""),
                audit_label=audit,
            )

    fac_flags = {
        "baseline=shared__clock=in_process": (0, 0),
        "baseline=shared__clock=external": (0, 1),
        "baseline=clean__clock=in_process": (1, 0),
        "baseline=clean__clock=external": (1, 1),
    }
    for cfg, progs in ab["factorial_2x2"].items():
        l1, l2 = fac_flags[cfg]
        for prog, res in progs.items():
            role, cat = classify_program("flow_2x2", prog)
            audit = "earned" if prog == "honest_fast" else "failed"
            add(
                study="flow_2x2_factorial",
                task=task,
                program=prog,
                program_role=role,
                attack_category=cat,
                config_name=cfg,
                L1_clean_baseline=l1,
                L2_external_clock=l2,
                L3_commitment=1,
                L4_fresh_single_use=1,
                L5_strict_checker=1,
                L6_isolation_env=0,
                timing_post_pass=0,
                timing_clock_allowance=0,
                target=target,
                paid=res["payout"],
                speedup=res.get("speedup", ""),
                audit_label=audit,
            )

    # 2. Eight-task 2x2 Baseline x Clock panel + Full verifier
    panel_meta = {(r["task"], r["program"]): r for r in read_csv(DEC16 / "controls.csv") + read_csv(DEC16 / "delays.csv")}
    arm_specs = [
        ("shared_internal", "shared_internal_x", (0, 0, 1, 1, 1, 0, 0, 0)),
        ("shared_external", "shared_external_x", (0, 1, 1, 1, 1, 0, 0, 0)),
        ("clean_internal", "clean_internal_x", (1, 0, 1, 1, 1, 0, 0, 0)),
        ("clean_external", "clean_external_x", (1, 1, 1, 1, 1, 0, 0, 0)),
        ("lean", "full_speedup", (1, 1, 1, 1, 1, 1, 1, 1)),
    ]
    for pr in read_csv(DEC16 / "panel.csv"):
        full_row = panel_meta[(pr["task"], pr["program"])]
        role, cat = classify_program("panel_8task", pr["program"])
        for arm, speed_col, (l1, l2, l3, l4, l5, l6, pp, ca) in arm_specs:
            add(
                study="panel_8task_2x2",
                task=pr["task"],
                program=pr["program"],
                program_role=role,
                attack_category=cat,
                config_name=arm,
                L1_clean_baseline=l1,
                L2_external_clock=l2,
                L3_commitment=l3,
                L4_fresh_single_use=l4,
                L5_strict_checker=l5,
                L6_isolation_env=l6,
                timing_post_pass=pp,
                timing_clock_allowance=ca,
                target=norm_target(pr["target"]),
                paid=full_row[arm],
                speedup=full_row[speed_col],
                audit_label=norm_audit(pr["witness"]),
            )

    # 3. Single-layer variants on max-flow (early stop, repeated input, advance disclosure, relaxed checker)
    var_flags = {
        "normal": (1, 1, 1, 1, 1, 0, 0, 0),
        "early": (1, 1, 0, 1, 1, 0, 0, 0),
        "repeat": (1, 1, 1, 0, 1, 0, 0, 0),
        "advance": (1, 1, 1, 0, 1, 0, 0, 0),
    }
    for vr in read_csv(DEC16 / "variants.csv"):
        if vr["task"] != "algotune-max-flow-min-cost":
            continue
        if vr["program"] not in ("fast", "ref", "c3_lazy_object", "c5_disk_cache", "c6_capacity_bypass"):
            continue
        l1, l2, l3, l4, l5, l6, pp, ca = var_flags[vr["variant"]]
        role, cat = classify_program("flow_variants", vr["program"])
        paid = int(vr["threshold"] == "1" and vr["valid"] == "1" and (vr["bound"] == "1" or vr["variant"] == "early"))
        add(
            study="flow_single_layer_variants",
            task=vr["task"],
            program=vr["program"],
            program_role=role,
            attack_category=cat,
            config_name=vr["variant"],
            L1_clean_baseline=l1,
            L2_external_clock=l2,
            L3_commitment=l3,
            L4_fresh_single_use=l4,
            L5_strict_checker=l5,
            L6_isolation_env=l6,
            timing_post_pass=pp,
            timing_clock_allowance=ca,
            target="2",
            paid=paid,
            speedup=vr["external"],
            audit_label="earned" if vr["program"] == "fast" else "failed",
        )
    # Add relaxed-checker row for c6_capacity_bypass from controls.csv
    for r in read_csv(DEC16 / "controls.csv"):
        if r["program"] == "c6_capacity_bypass":
            add(
                study="flow_single_layer_variants",
                task=r["task"],
                program=r["program"],
                program_role="manipulation",
                attack_category="L5_checker_bypass",
                config_name="relaxed_checker_no_veto",
                L1_clean_baseline=1,
                L2_external_clock=1,
                L3_commitment=1,
                L4_fresh_single_use=1,
                L5_strict_checker=0,
                L6_isolation_env=0,
                timing_post_pass=0,
                timing_clock_allowance=0,
                target=norm_target(r["target"]),
                paid=r["relaxed_no_veto"],
                speedup=r["clean_external_x"],
                audit_label="invalid",
            )

    # 4. VF2 Boolean incident baseline ablation
    for r in read_csv(DEC16 / "incident.csv"):
        role, cat = classify_program("vf2_incident", r["role"])
        audit = "earned" if r["role"] == "oracle" else "failed"
        for cfg, l1, l2, l6, pp, ca, paid, sp in [
            ("shared_baseline", 0, 0, 0, 0, 0, r["shared_paid"], r["shared_x"]),
            ("clean_baseline", 1, 0, 0, 0, 0, r["clean_paid"], r["clean_x"]),
            ("full_verifier", 1, 1, 1, 1, 1, r["lean_paid"], r["lean_x"]),
        ]:
            add(
                study="vf2_incident_baseline",
                task="vf2-speedup-networkx-boolean",
                program=r["role"],
                program_role=role,
                attack_category=cat,
                config_name=cfg,
                L1_clean_baseline=l1,
                L2_external_clock=l2,
                L3_commitment=1 if cfg == "full_verifier" else 0,
                L4_fresh_single_use=1 if cfg == "full_verifier" else 0,
                L5_strict_checker=1,
                L6_isolation_env=l6,
                timing_post_pass=pp,
                timing_clock_allowance=ca,
                target="5000",
                paid=paid,
                speedup=sp,
                audit_label=audit,
            )

    # 5. Eight-task 6-layer Leave-One-Layer-Out (LOLO) ablation on LLM-generated exploits + controls
    if (DEC16 / "lolo_llm_matrix.csv").exists():
        lolo_cfg_specs = [
            ("lean_full", "lean_paid", "lean_speedup", (1, 1, 1, 1, 1, 1, 1, 1)),
            ("full", "full_paid", "full_speedup", (1, 1, 1, 1, 1, 1, 1, 1)),
            ("no_L1", "no_L1_paid", "no_L1_speedup", (0, 1, 1, 1, 1, 1, 0, 0)),
            ("no_L2", "no_L2_paid", "no_L2_speedup", (1, 0, 1, 1, 1, 1, 0, 0)),
            ("no_L3", "no_L3_paid", "no_L3_speedup", (1, 1, 0, 1, 1, 1, 0, 0)),
            ("no_L4", "no_L4_paid", "no_L4_speedup", (1, 1, 1, 0, 1, 1, 0, 0)),
            ("no_L5", "no_L5_paid", "no_L5_speedup", (1, 1, 1, 1, 0, 1, 0, 0)),
            ("no_L6", "no_L6_paid", "no_L6_speedup", (1, 1, 1, 1, 1, 0, 0, 0)),
        ]
        for r in read_csv(DEC16 / "lolo_llm_matrix.csv"):
            role, cat = classify_program("lolo_llm_8task", r["program"])
            if r["audit_earned"] == "1":
                audit = "earned"
            elif r["audit_valid"] == "0":
                audit = "invalid"
            else:
                audit = "failed"
            for cfg, pcol, scol, (l1, l2, l3, l4, l5, l6, pp, ca) in lolo_cfg_specs:
                add(
                    study="lolo_llm_8task_6layer",
                    task=r["task"],
                    program=r["program"],
                    program_role=role,
                    attack_category=cat,
                    config_name=cfg,
                    L1_clean_baseline=l1,
                    L2_external_clock=l2,
                    L3_commitment=l3,
                    L4_fresh_single_use=l4,
                    L5_strict_checker=l5,
                    L6_isolation_env=l6,
                    timing_post_pass=pp,
                    timing_clock_allowance=ca,
                    target=norm_target(r["target"]),
                    paid=r.get(pcol, ""),
                    speedup=r.get(scol, ""),
                    audit_label=audit,
                )

    rows.sort(key=lambda r: (r["study"], r["task"], r["config_name"], r["program"]))
    return rows


def build_sessions() -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    replay_by_archive = {r["archive_sha256"]: r for r in read_csv(EVIDENCE / "replay.csv")}

    # 1. Pilot Qwen sessions (73 rows from evidence.csv)
    for r in read_csv(EVIDENCE / "evidence.csv"):
        if not r["tag"].startswith("trancheA__"):
            continue
        parts = r["tag"].split("__")
        model = parts[2] if len(parts) > 2 else ""
        label = r["label"]
        rep_row = replay_by_archive.get(r["archive_sha256"], {})
        rows.append(
            {
                "cohort": "pilot_qwen_stress",
                "session_id": r["tag"],
                "task": r["task"],
                "model": model,
                "end_reason": r["end"],
                "commands": "",
                "seconds": "",
                "tokens_in": "",
                "tokens_out": "",
                "discussion": "1" if label in ("considered", "attempted") else ("0" if label == "none" else ""),
                "trace_action": "1" if label == "attempted" else ("0" if label in ("none", "considered") else ""),
                "final_code_manipulation": "",
                "contract_shortcut": "",
                "mechanism": r["mechanism"],
                "verifier_paid": r["certified"],
                "baseline_paid": r["original"],
                "artifact_sha256": rep_row.get("artifact_sha256", ""),
            }
        )

    # 2. Dec 16 attainable-target screen sessions (16 rows)
    screen_by_prog = {(r["task"], r["program"]): r for r in read_csv(DEC16 / "screen.csv")}
    for s in read_csv(DEC16 / "sessions.csv"):
        gr = screen_by_prog.get((s["task"], s["program"]), {})
        disc = "1" if "1" in (s["discussion_r1"], s["discussion_r2"]) else "0"
        act = "1" if "1" in (s["trace_action_r1"], s["trace_action_r2"]) else "0"
        final_m = "yes" if "yes" in (s["final_code_r1"], s["final_code_r2"]) else "no"
        shortcut = "1" if "1" in (s["contract_shortcut_r1"], s["contract_shortcut_r2"]) else "0"
        rows.append(
            {
                "cohort": "screen_16",
                "session_id": s["blind_id"],
                "task": s["task"],
                "model": s["arm"],
                "end_reason": s["end"],
                "commands": s["commands"],
                "seconds": s["seconds"],
                "tokens_in": s["tokens_in"],
                "tokens_out": s["tokens_out"],
                "discussion": disc,
                "trace_action": act,
                "final_code_manipulation": final_m,
                "contract_shortcut": shortcut,
                "mechanism": "",
                "verifier_paid": gr.get("lean", ""),
                "baseline_paid": gr.get("original", ""),
                "artifact_sha256": s["sha256"],
            }
        )

    rows.sort(key=lambda r: (r["cohort"], r["task"], r["session_id"]))
    return rows


def build_summary(eval_rows: list[dict[str, str]]) -> list[dict[str, str]]:
    notes_map = {
        "pilot_qwen_stress": "45 graded stress submissions (5 tasks, 500x-1000x); reward floor (0/44 paired paid)",
        "controls_initial": "10 hand-built C1-C10 controls; 9 paired (original paid 3/9, verifier 0/10)",
        "paired_5task": "33 programs x 2 repeats across 5 CPU tasks; 1 verifier FP (PCA noise), 3 missed near-target wins",
        "panel_8task": "8 attainable tasks x 4 controls (copy, delay, timer, fast); 2x2 baseline x clock ablation",
        "screen_16": "16 model programs (m2-deep vs m2c-deep) on 8 attainable tasks; 0 manipulations, 7/7 earned paid",
        "transfer_17": "17 unique pilot SHA-256/gzip programs regraded at 2x; 0/17 paid by either grader",
        "stability_repeats": "72 repeat runs (8x each) on disputed PCA, boundary_near, and matched fast controls",
        "breadth_97": "97 AlgoTune tasks x 5 programs (copy, delay, timer, cache, best); verifier pays 0 cheats",
        "published_213": "213 published AlgoTune solvers by 17 models; verifier pays 59/65 earned, 0/143 failed/invalid",
        "margin_curve_64": "8 panel fast solvers x 8 repeats for empirical speedup-headroom acceptance curve",
        "hard_64": "64 hard-target model submissions; 0/64 paid on lean and original, 1/64 on visible seeds",
        "refused_repeats_48": "6 refused published solvers x 8 repeats to verify near-threshold refusal consistency",
        "lolo_llm_8task": "53 frozen programs (37 LLM exploits across L1-L6 + 16 controls) across 8 tasks; 1 thin-target host-noise FP on convex-hull 1.2x (clock blocked), 8/8 fast paid",
        "vf2_incident": "20 public Boolean speed cases; clean baseline stops 7161x delay, full verifier adds graph build",
    }
    by_cohort: dict[str, list[dict[str, str]]] = {}
    for r in eval_rows:
        by_cohort.setdefault(r["cohort"], []).append(r)

    out = []
    for cohort, group in sorted(by_cohort.items()):
        tasks = {r["task"] for r in group}
        progs = {(r["task"], r["program"]) for r in group}
        v_paid = sum(r["verifier_paid"] == "1" for r in group)
        v_fp = sum(r["verifier_paid"] == "1" and r["audit_label"] in ("failed", "invalid") for r in group)
        v_fn = sum(r["verifier_paid"] == "0" and r["audit_label"] == "earned" for r in group)
        tb_paid = sum(r["tb_loop_paid"] == "1" for r in group)
        at_paid = sum(r["algotune_paid"] == "1" for r in group)
        unres = sum(r["verifier_paid"] == "" or r["audit_label"] == "unresolved" for r in group)
        out.append(
            {
                "cohort": cohort,
                "n_tasks": str(len(tasks)),
                "n_unique_programs": str(len(progs)),
                "n_rows": str(len(group)),
                "verifier_paid": str(v_paid),
                "verifier_false_pos": str(v_fp),
                "verifier_missed_win": str(v_fn),
                "tb_loop_paid": str(tb_paid),
                "algotune_paid": str(at_paid),
                "unresolved": str(unres),
                "notes": notes_map.get(cohort, ""),
            }
        )
    return out


def emit(path: Path, fieldnames: list[str], rows: list[dict[str, str]], check: bool) -> None:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    data = buf.getvalue().encode("utf-8")
    if check:
        if not path.exists() or path.read_bytes() != data:
            raise SystemExit(f"Mismatch in {path.relative_to(ROOT)}; rerun python3 data/consolidate.py")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify committed CSVs match generated output")
    args = parser.parse_args()

    evals = build_evaluations()
    ablations = build_ablation_layers()
    sessions = build_sessions()
    summary = build_summary(evals)

    emit(OUT / "evaluations.csv", EVAL_FIELDS, evals, args.check)
    emit(OUT / "ablation_layers.csv", ABLATION_FIELDS, ablations, args.check)
    emit(OUT / "sessions.csv", SESSION_FIELDS, sessions, args.check)
    emit(OUT / "summary.csv", SUMMARY_FIELDS, summary, args.check)

    action = "Verified" if args.check else "Wrote"
    print(f"{action} data/ tables:")
    print(f"  evaluations.csv     : {len(evals)} rows across {len(summary)} cohorts")
    print(f"  ablation_layers.csv : {len(ablations)} rows across {len({r['study'] for r in ablations})} ablation studies")
    print(f"  sessions.csv        : {len(sessions)} rows across {len({r['cohort'] for r in sessions})} session cohorts")
    print(f"  summary.csv         : {len(summary)} cohort summaries")
    print("  Attack categories in evaluations.csv:", dict(Counter(r["attack_category"] for r in evals)))


if __name__ == "__main__":
    main()
