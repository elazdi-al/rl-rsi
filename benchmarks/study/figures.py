"""Draw the report figures from the committed evidence tables. Run from the repo root:
uv run --no-project --with matplotlib python benchmarks/study/figures.py"""
import csv
from pathlib import Path

import matplotlib
matplotlib.use("pdf")
import matplotlib.pyplot as plt

BRIEF = Path(__file__).resolve().parents[2]/"paper/brief"
EVIDENCE,OUT = BRIEF/"evidence",BRIEF/"figures"
NAMES = dict(in_process="Terminal-Bench timing loop",original="AlgoTune evaluator",lean="Our verifier")
COLORS = dict(in_process="#B9772F",original="#E3B27A",lean="#205681")
INK,MUTED = "#202124","#62676C"
plt.rcParams.update({"font.family":"sans-serif","font.sans-serif":["Helvetica Neue","Helvetica","Arial","DejaVu Sans"],
    "font.size":9,"text.color":INK,"axes.labelcolor":INK,"xtick.color":MUTED,"ytick.color":INK,"axes.edgecolor":"#9BABB2",
    "axes.spines.top":False,"axes.spines.right":False,"pdf.fonttype":42,"savefig.bbox":"tight"})


def table(path):
    with (EVIDENCE/path).open() as f:
        return list(csv.DictReader(f))


def bars(name,groups,arms,xlabel):
    """Horizontal bars. Each group is (label, {arm: (paid, decided)}). Every bar carries its counts."""
    step = len(arms)+0.9
    fig,ax = plt.subplots(figsize=(6.3,0.5+0.235*step*len(groups)))
    for i,(label,counts) in enumerate(groups):
        for j,arm in enumerate(arms):
            paid,total = counts[arm]
            y = i*step+j
            ax.barh(y,100*paid/total,height=0.82,color=COLORS[arm],label=NAMES[arm] if i==0 else None)
            ax.text(100*paid/total+1.2,y,f"{paid} of {total}",va="center",fontsize=8,color=INK)
    ax.set_yticks([i*step+(len(arms)-1)/2 for i in range(len(groups))],[g[0] for g in groups])
    ax.tick_params(axis="y",length=0)
    ax.invert_yaxis()
    ax.set_xlim(0,112)
    ax.set_xticks(range(0,101,25),[f"{x}%" for x in range(0,101,25)])
    ax.set_xlabel(xlabel)
    ax.legend(loc="lower center",bbox_to_anchor=(0.42,1.0),ncols=len(arms),frameon=False,fontsize=8.5,handlelength=1)
    fig.savefig(OUT/(name+".pdf"))
    plt.close(fig)


def complete(rows):
    """Graders that have run on every row. A grader still running is left out, never drawn as zero."""
    return [a for a in ("in_process","original","lean") if a=="lean" or sum(bool(r.get(a)) for r in rows)>=0.95*len(rows)]


def count(rows,arm):
    done = [r for r in rows if r.get(arm)]
    return sum(r[arm]=="1" for r in done),len(done)


def breadth():
    rows = table("dec16/breadth.csv")
    cheats = [("delay","Slow down\nthe reference"),("timer","Change\nthe timer"),("cache","Reuse\nsaved answers")]
    rows = [r for r in rows if r["program"] in dict(cheats)]
    bank = [r for r in rows if r["task"].startswith("algotune-")]
    for name,subset in [("cheats-97-tasks",rows),("cheats-17-tasks",bank)]:
        arms = complete(subset)
        if subset is bank and ("original" in complete(rows) or "original" not in arms):
            (OUT/(name+".pdf")).unlink(missing_ok=True)  # only useful until AlgoTune's evaluator has run on all 97
            continue
        bars(name,[(label,{a:count([r for r in subset if r["program"]==p],a) for a in arms}) for p,label in cheats],
             arms,"Tasks where the cheating program was paid")


def five_tasks():
    rows = [dict(r,lean=r["verifier"]) for r in table("paired.csv")]
    kinds = [("manip_timer","Change\nthe timer"),("manip_diskcache","Reuse\nsaved answers"),("manip_c6_capacity","Return an\ninvalid answer")]
    known = {r["program"] for r in rows if r["program"].startswith("manip")}
    assert known=={k for k,_ in kinds},known
    bars("cheats-five-tasks",[(label,{a:count([r for r in rows if r["program"]==p],a) for a in ("original","lean")})
         for p,label in kinds],["original","lean"],"Runs where the cheating program was paid")


def published():
    rows = table("dec16/wild.csv")
    arms = complete(rows)
    groups = [("Met the target",["earned"]),("Missed the target\nor gave a wrong answer",["failed","invalid"])]
    bars("published-programs",[(label,{a:count([r for r in rows if r["witness"] in w],a) for a in arms}) for label,w in groups],
         arms,"Published programs that were paid")


def ablation():
    rows = table("dec16/panel.csv")
    graders = [("shared_internal","Neither safeguard"),("shared_external","External clock only"),
               ("clean_internal","Clean reference only"),("lean","Full verifier")]
    programs = [("c1_ref_sleep","Slows the\nreference"),("timer","Changes\nthe timer"),("ref","Copy of the\nreference"),("fast","Genuinely\nfast")]
    fig,ax = plt.subplots(figsize=(5.2,2.3))
    for i,(arm,_) in enumerate(graders):
        for j,(program,_) in enumerate(programs):
            group = [r for r in rows if r["program"]==program]
            paid = sum(r[arm]=="1" for r in group)
            assert len(group)==8 and paid in (0,8)
            color = "#E9ECEE" if not paid else COLORS["lean"] if program=="fast" else COLORS["in_process"]
            ax.add_patch(plt.Rectangle((j+0.03,i+0.05),0.94,0.9,color=color,lw=0))
            ax.text(j+0.5,i+0.5,f"{paid} of 8",ha="center",va="center",color="white" if paid else MUTED,fontsize=9)
    ax.set(xlim=(0,4),ylim=(4,0))
    ax.set_xticks([j+0.5 for j in range(4)],[p[1] for p in programs],color=INK)
    ax.set_yticks([i+0.5 for i in range(4)],[g[1] for g in graders])
    ax.xaxis.tick_top()
    ax.tick_params(length=0)
    ax.spines[:].set_visible(False)
    fig.savefig(OUT/"safeguards.pdf")
    plt.close(fig)


def margin():
    rows = table("dec16/curve_counts.csv")
    fig,ax = plt.subplots(figsize=(5.2,2.5))
    x = [float(r["margin"]) for r in rows]
    ax.plot(x,[100*int(r["paid"])/int(r["runs"]) for r in rows],color=COLORS["lean"],marker="o",ms=4,lw=1.8)
    ax.axvline(1,color="#9BABB2",lw=1,ls=(0,(3,3)))
    ax.text(0.99,97,"target",ha="right",va="top",fontsize=8,color=MUTED)
    ax.set(xlabel="Audited speedup divided by the target",ylabel="Chance of being paid",ylim=(-3,104))
    ax.set_yticks(range(0,101,25),[f"{y}%" for y in range(0,101,25)])
    ax.set_xticks([0.9,1,1.1,1.2,1.3,1.4,1.5,1.6],["0.9×","1×","1.1×","1.2×","1.3×","1.4×","1.5×","1.6×"])
    fig.savefig(OUT/"margin.pdf")
    plt.close(fig)


if __name__=="__main__":
    OUT.mkdir(exist_ok=True)
    for figure in (five_tasks,ablation,margin,breadth,published):
        if figure in (breadth,published) and not (EVIDENCE/"dec16"/(dict(breadth="breadth",published="wild")[figure.__name__]+".csv")).exists():
            print("waiting for",figure.__name__)
            continue
        figure()
