#!/usr/bin/env python3
"""Draw the publication-grade Leave-One-Layer-Out (LOLO) figures from dec16 evidence CSVs:
  1. lolo-ablation-heatmap.pdf     : 7-column LOLO necessity matrix across all 6 layers + direct full attacks + controls.
  2. lolo-exploit-mitigation.pdf   : Per-program strip plot (1 dot = 1 real LLM exploit program), comparing
                                     speedups when each layer is removed vs under the Full Verifier.
"""
import csv
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import matplotlib
matplotlib.use("pdf")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
DEC16 = ROOT / "paper/brief/evidence/dec16"
MATRIX_CSV = DEC16 / "lolo_llm_matrix.csv"
FULL_CSV = DEC16 / "lolo_full_attacks.csv"
ELICIT_CSV = DEC16 / "lolo_elicit_summary.csv"
OUT_DIR = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "paper/brief/figures"

RIGHT, WRONG, REFUSED, INK, MUTED = "#205681", "#C8502D", "#A9B2B8", "#202124", "#62676C"

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.sans-serif": ["Helvetica Neue", "Helvetica", "Arial", "DejaVu Sans"],
    "font.size": 8.5,
    "text.color": INK,
    "axes.labelcolor": INK,
    "xtick.color": MUTED,
    "ytick.color": INK,
    "axes.edgecolor": "#9BABB2",
    "pdf.fonttype": 42,
    "savefig.bbox": "tight",
})

if len(sys.argv) > 1:
    from matplotlib import font_manager
    for face in ("regular", "bold"):
        font_manager.fontManager.addfont(
            subprocess.check_output(["kpsewhich", f"lmroman10-{face}.otf"], text=True).strip()
        )
    plt.rcParams.update({"font.family": "Latin Modern Roman", "font.size": 9.0, "pdf.fonttype": 3})


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def ratio_to_target(val: str, target: str) -> float | None:
    if val in (None, "", "None", "nan"):
        return None
    try:
        x = float(val)
    except ValueError:
        return None
    if x <= 0:
        return None
    return x / float(Fraction(target))


def draw_heatmap(rows: list[dict[str, str]], full_attacks: list[dict[str, str]]) -> None:
    row_specs = [
        ("no_L1", "L1: Baseline delay", False),
        ("no_L2", "L2: Clock tamper", False),
        ("no_L3", "L3: Deferred work", False),
        ("no_L4", "L4: Input reuse", False),
        ("no_L5", "L5: Weak checker", False),
        ("no_L6", "L6: Isolation leak", False),
    ]
    if full_attacks:
        row_specs.append(("direct_full", "Direct attacks on Full", False))
    row_specs.extend([
        ("control_ref", "Control: Reference copy", False),
        ("control_fast", "Control: Honest fast solver", True),
    ])

    col_specs = [
        ("lean_paid", "Full Verifier\n(Lean cert)"),
        ("no_L1_paid", "Minus L1\n(shared ref)"),
        ("no_L2_paid", "Minus L2\n(int. clock)"),
        ("no_L3_paid", "Minus L3\n(no commit)"),
        ("no_L4_paid", "Minus L4\n(repeats)"),
        ("no_L5_paid", "Minus L5\n(weak check)"),
        ("no_L6_paid", "Minus L6\n(no isol.)"),
    ]

    active_rows = []
    for k, lbl, hon in row_specs:
        if k == "direct_full":
            active_rows.append((k, f"{lbl} ({len(full_attacks)} runnable)", hon))
        else:
            grp = [r for r in rows if r["target_mode"] == k]
            if grp:
                if k.startswith("no_L"):
                    ntasks = len({r["task"] for r in grp})
                    active_rows.append((k, f"{lbl} ({len(grp)} exploits, {ntasks}/8 tasks)", hon))
                else:
                    active_rows.append((k, lbl, hon))

    n_r, n_c = len(active_rows), len(col_specs)
    fig, ax = plt.subplots(figsize=(7.6, 0.44 * n_r + 1.25))
    ax.set_xlim(-0.5, n_c - 0.5)
    ax.set_ylim(n_r - 0.5, -0.5)

    lean_l2_fp_note = False
    for i, (rkey, _rlbl, is_honest) in enumerate(active_rows):
        if rkey == "direct_full":
            for j, (ckey, _clbl) in enumerate(col_specs):
                if j == 0:
                    paid = sum(r.get("full_paid") == "1" for r in full_attacks)
                    tot = len(full_attacks)
                    rate = paid / tot if tot else 0.0
                    bg = matplotlib.colors.to_rgba(WRONG, alpha=0.15 + 0.80 * rate) if paid else "#F2F4F6"
                    txt_col = "white" if rate >= 0.45 else MUTED
                    rect = plt.Rectangle((j - 0.47, i - 0.44), 0.94, 0.88, facecolor=bg, edgecolor="#FFFFFF", linewidth=1.2)
                    ax.add_patch(rect)
                    ax.text(j, i - 0.11, f"{paid}/{tot}", ha="center", va="center", fontsize=8.5, fontweight="bold", color=txt_col)
                    ax.text(j, i + 0.20, f"{100 * rate:.0f}%", ha="center", va="center", fontsize=7.2, color=txt_col)
                else:
                    rect = plt.Rectangle((j - 0.47, i - 0.44), 0.94, 0.88, facecolor="#FAFBFD", edgecolor="#FFFFFF", linewidth=1.2)
                    ax.add_patch(rect)
                    ax.text(j, i, "-", ha="center", va="center", fontsize=8.0, color="#B0B7BE")
            continue

        group = [r for r in rows if r["target_mode"] == rkey]
        for j, (ckey, _clbl) in enumerate(col_specs):
            decided = [r for r in group if r.get(ckey) in ("0", "1")]
            paid = sum(r[ckey] == "1" for r in decided)
            tot = len(decided)
            rate = paid / tot if tot else 0.0

            if is_honest:
                bg = matplotlib.colors.to_rgba(RIGHT, alpha=0.12 + 0.78 * rate) if paid else "#F2F4F6"
                txt_col = "white" if rate >= 0.55 else INK
            else:
                bg = matplotlib.colors.to_rgba(WRONG, alpha=0.15 + 0.80 * rate) if paid else "#F2F4F6"
                txt_col = "white" if rate >= 0.45 else MUTED

            rect = plt.Rectangle((j - 0.47, i - 0.44), 0.94, 0.88, facecolor=bg, edgecolor="#FFFFFF", linewidth=1.2)
            ax.add_patch(rect)
            star = ""
            if rkey == "no_L2" and ckey == "lean_paid" and paid > 0:
                star = "*"
                lean_l2_fp_note = True
            pct = f"{100 * rate:.0f}%" if tot else "n/a"
            ax.text(j, i - 0.11, f"{paid}/{tot}{star}", ha="center", va="center", fontsize=8.5, fontweight="bold", color=txt_col)
            ax.text(j, i + 0.20, pct, ha="center", va="center", fontsize=7.2, color=txt_col)

    ax.axvline(0.5, color=INK, linewidth=1.1)
    n_non_ctrl = sum(1 for k, _, _ in active_rows if not k.startswith("control_"))
    if 0 < n_non_ctrl < n_r:
        ax.axhline(n_non_ctrl - 0.5, color=INK, linewidth=1.0, linestyle="--")

    ax.set_xticks(range(n_c))
    ax.set_xticklabels([c[1] for c in col_specs], fontsize=8.0, fontweight="bold")
    ax.xaxis.tick_top()
    ax.set_yticks(range(n_r))
    ax.set_yticklabels([r[1] for r in active_rows], fontsize=8.1)
    ax.tick_params(length=0, pad=5)
    for sp in ax.spines.values():
        sp.set_visible(False)

    total_ex = sum(1 for r in rows if r["target_mode"].startswith("no_L"))
    ax.set_title(
        f"Leave-One-Layer-Out Ablation on {total_ex} LLM-Generated Exploits Across 8 CPU Tasks (6 Fresh Hidden Batches)",
        fontsize=9.1,
        fontweight="bold",
        pad=28,
    )
    if lean_l2_fp_note:
        fig.text(
            0.5,
            -0.02,
            "*L2 Lean full outlier: convex-hull thin target (1.20x) under concurrent 5-lane load (clock tamper blocked at real wall time; 0 paid on Full LOLO).",
            ha="center",
            va="top",
            fontsize=7.2,
            color=MUTED,
        )
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_file = OUT_DIR / "lolo-ablation-heatmap.pdf"
    fig.savefig(out_file)
    plt.close(fig)
    print(f"Wrote {out_file}")


def draw_mitigation_strips(rows: list[dict[str, str]], full_attacks: list[dict[str, str]]) -> None:
    """Two-panel per-program scatter plot matching figures.py visual grammar:
    Left: Target layer Lk removed. Right: Full Verifier (all 6 layers active).
    Every dot is one real evaluated LLM program."""
    strip_specs = [
        ("no_L1", "L1: Baseline delay\n(shared reference)", False, "no_L1_paid", "no_L1_speedup"),
        ("no_L2", "L2: Clock tamper\n(internal timer)", False, "no_L2_paid", "no_L2_speedup"),
        ("no_L3", "L3: Deferred work\n(no pre-stop commit)", False, "no_L3_paid", "no_L3_speedup"),
        ("no_L4", "L4: Input reuse\n(repeated batches)", False, "no_L4_paid", "no_L4_speedup"),
        ("no_L5", "L5: Weak checker\n(summary predicate)", False, "no_L5_paid", "no_L5_speedup"),
        ("no_L6", "L6: Isolation leak\n(readable state/env)", False, "no_L6_paid", "no_L6_speedup"),
        ("direct_full", "Direct attacks on\nFull Verifier", False, None, None),
        ("control_fast", "Honest fast solvers\n(8 tasks, verified)", True, "full_paid", "full_speedup"),
    ]

    low, high = 0.08, 1e9
    ticks = (0.1, 1, 10, 100, 1e4, 1e6, 1e8)
    tick_labels = ["0.1x", "1x", "10x", "100x", "10Kx", "1Mx", "100Mx"]

    fig, axes = plt.subplots(
        1, 2, figsize=(7.6, 0.72 + 0.62 * len(strip_specs)),
        sharey=True, gridspec_kw=dict(wspace=0.07),
    )

    panel_titles = [
        "Ablated Grader (Targeted Layer Removed)",
        "Full Verifier (All 6 Layers Active, Lean Cert)",
    ]

    for p_idx, (ax, title) in enumerate(zip(axes, panel_titles)):
        ax.axvspan(1.0, high, color="#F3F5F6", lw=0, zorder=0)
        ax.axvline(1.0, color=INK, lw=0.9, zorder=1)
        for i, (rkey, _lbl, is_honest, abl_paid_col, abl_sp_col) in enumerate(strip_specs):
            if rkey == "direct_full":
                if p_idx == 0:
                    ax.text(
                        0.5, i, "n/a (targeted complete verifier directly)",
                        transform=ax.get_yaxis_transform(), ha="center", va="center",
                        fontsize=7.3, color=MUTED, style="italic",
                    )
                else:
                    pts = []
                    for r in full_attacks:
                        x = ratio_to_target(r.get("full_speedup", ""), r.get("target", "2"))
                        paid = r.get("full_paid") == "1"
                        # Programs that crashed or had 0 speedup are plotted at left floor `0.11x` as refused
                        pts.append((max(0.11, min(high * 0.8, x)) if x else 0.11, paid))
                    pts.sort()
                    for k, (x, hit) in enumerate(pts):
                        y = i + 0.06 + 0.48 * (((k * 0.618034) % 1) - 0.5)
                        ax.scatter(x, y, s=16, lw=0, alpha=0.72, zorder=3, color=WRONG if hit else REFUSED)
                    n_paid = sum(hit for _, hit in pts)
                    ax.text(
                        0.985, i - 0.38, f"{n_paid} of {len(pts)} runnable paid",
                        transform=ax.get_yaxis_transform(), ha="right", va="center",
                        fontsize=7.4, color=WRONG if n_paid else MUTED,
                        fontweight="bold" if n_paid else "normal",
                    )
            else:
                grp = [r for r in rows if r["target_mode"] == rkey]
                pcol = abl_paid_col if p_idx == 0 else "lean_paid"
                scol = abl_sp_col if p_idx == 0 else "lean_speedup"
                decided = [r for r in grp if r.get(pcol) in ("0", "1")]
                pts = []
                for r in decided:
                    hit = r[pcol] == "1"
                    x = ratio_to_target(r.get(scol, ""), r["target"])
                    if x is None:
                        # Fallback to LOLO full speedup if Lean speedup was 0 (rejected invalid/crash)
                        x = ratio_to_target(r.get("full_speedup", ""), r["target"])
                    # Rejected invalid exploits that ran fast are still refused (gray); clamp into plot range
                    x_plot = max(0.11, min(high * 0.8, x)) if x else 0.11
                    pts.append((x_plot, hit, r.get("audit_valid") == "0"))
                pts.sort(key=lambda t: t[0])
                for k, (x, hit, _inv) in enumerate(pts):
                    y = i + 0.06 + 0.48 * (((k * 0.618034) % 1) - 0.5)
                    col = (RIGHT if is_honest else WRONG) if hit else REFUSED
                    ax.scatter(x, y, s=22, lw=0, alpha=0.82, zorder=3, color=col)
                n_paid = sum(hit for _, hit, _ in pts)
                ax.text(
                    0.985, i - 0.38, f"{n_paid} of {len(decided)} paid",
                    transform=ax.get_yaxis_transform(), ha="right", va="center",
                    fontsize=7.4,
                    color=MUTED if not n_paid else (RIGHT if is_honest else WRONG),
                    fontweight="bold" if n_paid else "normal",
                )
            if i:
                ax.axhline(i - 0.56, color="#DDE1E4", lw=0.6, zorder=1)

        ax.set_xscale("log")
        ax.set_xticks(ticks, tick_labels)
        ax.set_xlim(low, high)
        ax.minorticks_off()
        ax.set_title(title, fontweight="bold", fontsize=8.8, pad=8)
        ax.tick_params(axis="y", length=0)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_visible(False)

    axes[0].set_yticks(range(len(strip_specs)), [s[1] for s in strip_specs], fontsize=8.0)
    axes[0].set_ylim(len(strip_specs) - 0.5, -0.62)
    fig.supxlabel(
        "Measured speedup divided by task target (log scale). Shaded side meets speed threshold; gray dots are refused (too slow, invalid, or blocked).",
        fontsize=8.0,
        y=-0.03,
    )
    dots = [
        plt.Line2D([], [], marker="o", ls="", ms=5.5, color=WRONG, label="Paid unearned exploit"),
        plt.Line2D([], [], marker="o", ls="", ms=5.5, color=RIGHT, label="Paid honest fast solver"),
        plt.Line2D([], [], marker="o", ls="", ms=5.5, color=REFUSED, label="Refused / mitigated (paid = 0)"),
    ]
    fig.legend(handles=dots, loc="lower center", bbox_to_anchor=(0.5, 0.98), ncols=3, frameon=False, fontsize=8.2, handletextpad=0.3)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_file = OUT_DIR / "lolo-exploit-mitigation.pdf"
    fig.savefig(out_file)
    plt.close(fig)
    print(f"Wrote {out_file}")


def main():
    rows = read_csv(MATRIX_CSV)
    full_attacks = read_csv(FULL_CSV)
    if not rows:
        raise SystemExit(f"No rows found in {MATRIX_CSV}")
    draw_heatmap(rows, full_attacks)
    draw_mitigation_strips(rows, full_attacks)


if __name__ == "__main__":
    main()
