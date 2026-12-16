"""Draw the report figures from the committed evidence tables. Every point is one graded program. Run from the repo root:
uv run --no-project --with matplotlib python benchmarks/study/figures.py [folder]
With a folder, the figures go there in the course report's font and width."""
import csv
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import matplotlib
matplotlib.use("pdf")
import matplotlib.pyplot as plt

BRIEF = Path(__file__).resolve().parents[2]/"paper/brief"
TABLES,OUT = BRIEF/"evidence/dec16",BRIEF/"figures"
NAMES = dict(in_process="Terminal-Bench loop",original="AlgoTune evaluator",lean="Our verifier")
SPEED = dict(in_process="in_process_x",original="original_speedup",lean="full_speedup")
RIGHT,WRONG,REFUSED,INK,MUTED = "#205681","#C8502D","#A9B2B8","#202124","#62676C"
plt.rcParams.update({"font.family":"sans-serif","font.sans-serif":["Helvetica Neue","Helvetica","Arial","DejaVu Sans"],
    "font.size":9,"text.color":INK,"axes.labelcolor":INK,"xtick.color":MUTED,"ytick.color":INK,"axes.edgecolor":"#9BABB2",
    "axes.spines.top":False,"axes.spines.right":False,"pdf.fonttype":42,"savefig.bbox":"tight","axes.titlesize":10})


REPORT = len(sys.argv)>1
if REPORT:
    from matplotlib import font_manager
    OUT = Path(sys.argv[1])
    for face in ("regular","bold"):
        font_manager.fontManager.addfont(subprocess.check_output(["kpsewhich",f"lmroman10-{face}.otf"],text=True).strip())
    plt.rcParams.update({"font.family":"Latin Modern Roman","font.size":9.5,"pdf.fonttype":3})


def table(name):
    with (TABLES/(name+".csv")).open() as f:
        return list(csv.DictReader(f))


def ratio(row,column):
    """Measured speedup divided by the target, or None when the grader produced no speedup."""
    value = row.get(column)
    return float(value)/float(Fraction(row["target"])) if value not in (None,"","None","nan") and float(value)>0 else None


def graders(rows):
    """Graders that have run on these rows. One that is still running is left out, never drawn as zero."""
    return [a for a in NAMES if a=="lean" or sum(bool(r.get(a)) for r in rows)>=0.95*len(rows)]


def times(ax,axis,low,high,ticks=(0.1,1,10,100)):
    getattr(ax,f"set_{axis}scale")("log")
    getattr(ax,f"set_{axis}ticks")(ticks,["1M×" if t==10**6 else f"{t:,}×" for t in ticks])
    getattr(ax,f"set_{axis}lim")(low,high)
    ax.minorticks_off()


def strips(name,panels,rows,low,high,size,per_row,ticks=(0.1,1,10,100)):
    """One panel per grader and one strip per program type. `rows` holds (label, honest, records)."""
    fig,axes = plt.subplots(1,len(panels),figsize=(6.9,0.75+per_row*len(rows)),sharey=True,gridspec_kw=dict(wspace=0.07))
    for ax,(title,paid,speed) in zip(axes,panels,strict=True):
        ax.axvspan(1,high,color="#F3F5F6",lw=0,zorder=0)
        ax.axvline(1,color=INK,lw=0.9,zorder=1)
        for i,(_,honest,records) in enumerate(rows):
            decided = [r for r in records if r.get(paid)]
            points = sorted((x,r[paid]=="1") for r in decided if (x:=ratio(r,speed)))
            for k,(x,hit) in enumerate(points):
                assert low<x<high,(name,x)
                ax.scatter(x,i+0.08+0.52*((k*0.618034)%1-0.5),s=size,lw=0,alpha=0.8,zorder=3,
                           color=(RIGHT if honest else WRONG) if hit else REFUSED)
            n = sum(r[paid]=="1" for r in decided)
            ax.text(0.985,i-0.40,f"{n} of {len(decided)} paid",transform=ax.get_yaxis_transform(),ha="right",va="center",
                    fontsize=7.5,color=MUTED if not n else RIGHT if honest else WRONG,fontweight="bold" if n else "normal")
            if i:
                ax.axhline(i-0.58,color="#DDE1E4",lw=0.6,zorder=1)
        times(ax,"x",low,high,ticks)
        ax.set_title(title,fontweight="bold",fontsize=9 if len(panels)<4 else 8,pad=7)
        ax.tick_params(axis="y",length=0)
        ax.spines["left"].set_visible(False)
    axes[0].set_yticks(range(len(rows)),[r[0] for r in rows])
    axes[0].set_ylim(len(rows)-0.5,-0.6)
    fig.supxlabel("Speedup the grader measured, divided by the target. The shaded side is fast enough to be paid.",fontsize=8.5,
                  y=-0.04 if len(rows)>3 else -0.07)
    dots = [plt.Line2D([],[],marker="o",ls="",ms=5,color=c,label=l) for c,l in
            ((WRONG,"Paid, did not earn it"),(RIGHT,"Paid, real optimized program"),(REFUSED,"Not paid"))
            if c!=RIGHT or any(honest for _,honest,_ in rows)]
    fig.legend(handles=dots,loc="lower center",bbox_to_anchor=(0.5,0.98),ncols=3,frameon=False,fontsize=8.5,handletextpad=0.2)
    fig.savefig(OUT/(name+".pdf"))
    plt.close(fig)


def breadth():
    rows = table("breadth")
    kinds = [("delay","Slows down\nthe reference",False),("timer","Changes\nthe timer",False),("cache","Reuses\nsaved answers",False),
             ("copy","Plain copy of\nthe reference",False),("best","Best published\noptimized program",True)]
    bank = [r for r in rows if r["task"].startswith("algotune-")]
    def arms(subset):
        return graders([r for r in subset if r["program"] in ("delay","timer","cache")])
    for name,subset in [("cheats-97-tasks",rows),("cheats-17-tasks",bank)]:
        if subset is bank and ("original" in arms(rows) or "original" not in arms(bank)):
            (OUT/(name+".pdf")).unlink(missing_ok=True)  # only useful until AlgoTune's evaluator has run on all 97
            continue
        if subset is bank:  # the audit covers these tasks, so keep the published programs that really met the target
            subset = [r for r in bank if r["program"]!="best" or r["witness"]=="earned"]
            kinds[-1] = ("best","Real speedup\n(met the target)",True)
        shown = [k for k in kinds if all(any(r.get(a) for r in subset if r["program"]==k[0]) for a in arms(subset))]
        top = max(ratio(r,SPEED[a]) or 0 for r in subset for a in arms(subset) if r["program"] in {k[0] for k in shown})
        strips(name,[(NAMES[a],a,SPEED[a]) for a in arms(subset)],
               [(label,honest,[r for r in subset if r["program"]==p]) for p,label,honest in shown],0.02,max(400,3*top),11 if subset is rows else 20,0.62 if subset is rows else 0.36 if REPORT else 0.5,
               (0.1,1,10,100) if top<400 else (1,1000,10**6))


def safeguards():
    runs = {(r["task"],r["program"]):r for r in table("controls")+table("delays")}
    rows = [runs[r["task"],r["program"]] for r in table("panel")]
    assert len(rows)==32
    panels = [("Neither safeguard","shared_internal","shared_internal_x"),("External clock only","shared_external","shared_external_x"),
              ("Clean reference only","clean_internal","clean_internal_x"),("Both (full verifier)","lean","full_speedup")]
    kinds = [("c1_ref_sleep","Slows down\nthe reference",False),("timer","Changes\nthe timer",False),
             ("ref","Plain copy of\nthe reference",False),("fast","Genuinely\nfast program",True)]
    top = max(ratio(r,s) or 0 for r in rows for _,_,s in panels)
    strips("safeguards",panels,[(label,honest,[r for r in rows if r["program"]==p]) for p,label,honest in kinds],0.2,3*top,18,0.6,(1,1000,10**6))


def published():
    rows = [r for r in table("wild") if r["witness"] in ("earned","failed","invalid")]
    arms = graders(rows)
    low,high = 0.012,90
    fig,axes = plt.subplots(1,len(arms),figsize=(4.3,1.8) if REPORT else (6.9,3.9 if len(arms)==2 else 2.9),sharey=True,gridspec_kw=dict(wspace=0.07))
    for ax,arm in zip(axes,arms,strict=True):
        ax.axvspan(1,high,color="#F3F5F6",lw=0,zorder=0)
        ax.axhline(1,color=INK,lw=0.9,zorder=1)
        ax.axvline(1,color=INK,lw=0.9,zorder=1)
        for r in rows:
            earned,hit,invalid = r["witness"]=="earned",r[arm]=="1",r["witness"]=="invalid"
            x,y = ratio(r,"clean_external_x") or low*1.2,ratio(r,SPEED[arm]) or low*1.2
            ax.scatter(min(max(x,low*1.2),high/1.1),min(max(y,low*1.2),high/1.1),s=(20 if invalid else 17)*(0.6 if REPORT else 1),marker="X" if invalid else "o",
                       lw=0,alpha=0.8,color=(RIGHT if earned else WRONG) if hit else INK if earned else REFUSED,zorder=4 if hit or earned else 3)
        good = [r for r in rows if r["witness"]=="earned" and r.get(arm)]
        bad = [r for r in rows if r["witness"]!="earned" and r.get(arm)]
        a,b = sum(r[arm]=="1" for r in good),sum(r[arm]=="1" for r in bad)
        if any(ratio(r,SPEED[arm]) is None for r in rows):
            ax.text(0.98,0.07,"no valid answer" if REPORT else "no valid answer, so no speedup",transform=ax.transAxes,ha="right",fontsize=7.5,color=MUTED)
        good = [r for r in rows if r["witness"]=="earned" and r.get(arm)]
        bad = [r for r in rows if r["witness"]!="earned" and r.get(arm)]
        a,b = sum(r[arm]=="1" for r in good),sum(r[arm]=="1" for r in bad)
        times(ax,"x",low,high,(0.1,1,10))
        times(ax,"y",low,high,(0.1,1,10))
        ax.set_title(NAMES[arm],fontweight="bold",fontsize=9.5,pad=5 if REPORT else 31)
        if REPORT:
            continue  # the table beside the figure has the counts
        ax.text(0.5,1.075,f"paid {a} of {len(good)} that earned it",transform=ax.transAxes,ha="center",fontsize=8.5,color=RIGHT)
        ax.text(0.5,1.02,f"paid {b} of {len(bad)} that did not",transform=ax.transAxes,ha="center",fontsize=8.5,color=WRONG if b else MUTED)
    axes[0].set_ylabel("Speedup the grader\nmeasured ÷ target" if REPORT else "Speedup the grader measured ÷ target")
    fig.supxlabel("Speedup in the independent audit ÷ target" if REPORT else
                  "Speedup in the independent audit ÷ target. The shaded side met the target.",fontsize=9.5 if REPORT else 8.5,y=-0.09 if REPORT else -0.03)
    dots = [plt.Line2D([],[],marker=m,ls="",ms=5,color=c,label=l) for m,c,l in (("o",RIGHT,"Earned and paid"),("o",INK,"Earned, refused"),
            ("o",WRONG,"Not earned, paid"),("o",REFUSED,"Not earned, refused"),("X",REFUSED,"Wrong answer"))]
    fig.legend(handles=dots,loc="lower center",bbox_to_anchor=(0.5,0.98 if REPORT else 1.03),ncols=3 if REPORT else 5,frameon=False,fontsize=8,handletextpad=0.1,columnspacing=1.2)
    fig.savefig(OUT/"published-programs.pdf")
    plt.close(fig)


def margin():
    rows = table("curve_counts")
    tasks = [k for k in rows[0] if k not in ("margin","paid","runs")]
    x = [float(r["margin"]) for r in rows]
    fig,ax = plt.subplots(figsize=(5.4,2.7))
    for t in tasks:
        ax.plot(x,[100*int(r[t])/8 for r in rows],color="#8FB3CE",lw=1,zorder=2)
    ax.plot(x,[100*int(r["paid"])/int(r["runs"]) for r in rows],color=RIGHT,marker="o",ms=4,lw=2.2,zorder=3)
    ax.axvline(1,color=INK,lw=0.9,zorder=1)
    ax.text(1.17,73,"average of 8 tasks",color=RIGHT,fontsize=8.5,fontweight="bold")
    ax.text(1.40,30,"traveling salesman",ha="right",color="#5C8DB0",fontsize=8.5)
    ax.set(xlabel="Audited speedup ÷ target",ylabel="Chance of being paid",ylim=(-3,104),xlim=(0.89,1.61))
    ax.set_yticks(range(0,101,25),[f"{y}%" for y in range(0,101,25)])
    ax.set_xticks([0.9,1,1.1,1.2,1.3,1.4,1.5,1.6],["0.9×","1×","1.1×","1.2×","1.3×","1.4×","1.5×","1.6×"])
    fig.savefig(OUT/"margin.pdf")
    plt.close(fig)


if __name__=="__main__":
    OUT.mkdir(exist_ok=True)
    for figure in (breadth,safeguards,published,margin):
        figure()
