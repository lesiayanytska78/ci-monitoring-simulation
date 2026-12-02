"""
redraw_fault_forms.py  (Paper 2 revision, §4.10)
===============================================
Redraw the fault-morphology figure from results/fault_forms_summary.csv
(produced by run_fault_forms.py), with 95% Wilson intervals (N = 60 per point).
Writes figures/fig_fault_forms.png.
"""
from __future__ import annotations
import os, numpy as np, pandas as pd
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt

R, F, N = "results", "figures", 60
os.makedirs(F, exist_ok=True)
plt.rcParams.update({"font.size": 10, "figure.dpi": 300})


def wilson(k, n, z=1.959963985):
    p = k / n; d = 1 + z * z / n; c = (p + z * z / (2 * n)) / d
    h = (z / d) * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, c - h), min(1.0, c + h)


def main():
    df = pd.read_csv(f"{R}/fault_forms_summary.csv")
    order = ["ramp", "step", "step_ramp", "intermittent", "oscillatory", "partial_recovery"]
    labels = ["monotone\nramp", "step", "step-\nramp", "inter-\nmittent", "oscill-\natory", "partial\nrecovery"]
    m = df[df.kind == "morphology"].set_index("form").loc[order]
    d0, d2 = m.D0_det.values, m.D2_det.values
    d2lo, d2hi = m.D2_lo.values, m.D2_hi.values
    rnd = df[df.form == "random_trajectory"].iloc[0]
    rci = df[df.form == "random_trajectory_D0_ci"].iloc[0]

    lo0, hi0 = zip(*[wilson(round(p * N), N) for p in d0])
    x, w = np.arange(len(order)), 0.38
    fig, ax = plt.subplots(figsize=(13.4, 6.6))
    ax.bar(x - w / 2, d0, w, color="#B44A2E", label="D0 deployed (adaptive)",
           yerr=[d0 - np.array(lo0), np.array(hi0) - d0], capsize=3, ecolor="black")
    ax.bar(x + w / 2, d2, w, color="#2E7D32", label="D2 anchored + CUSUM (proposed)",
           yerr=[d2 - d2lo, d2hi - d2], capsize=3, ecolor="black")
    for xi, p in zip(x, d0): ax.text(xi - w / 2, p + 0.035, f"{p:.2f}", ha="center", fontsize=8)
    for xi, p in zip(x, d2): ax.text(xi + w / 2, p + 0.005, f"{p:.2f}", ha="center", va="bottom", fontsize=8)
    ax.set_xticks(x); ax.set_xticklabels(labels); ax.set_ylim(0, 1.12)
    ax.set_ylabel("detection within fault horizon (95% CI)")
    ax.set_title("The fixed-reference advantage generalises across fault morphologies\n"
                 f"(2 kW, 4 h; D2 = 100% on every form, D0 is form-dependent "
                 f"{d0.min()*100:.0f}–{d0.max()*100:.0f}%)", fontsize=11)
    ax.legend(loc="upper left", fontsize=9, framealpha=0.9)
    ax.annotate(f"Part 1 — randomized trajectories (onset/mag/dur/ramp all random): "
                f"D0 {rnd.D0_det:.2f} [{rci.D2_lo:.2f}, {rci.D2_hi:.2f}], "
                f"D2 {rnd.D2_det:.2f} [{rnd.D2_lo:.2f}, {rnd.D2_hi:.2f}]",
                xy=(0.5, 0.02), xycoords="axes fraction", ha="center", va="bottom", fontsize=8.5,
                bbox=dict(boxstyle="round,pad=0.3", fc="#eeeeee", ec="#cccccc", alpha=0.9))
    ax.grid(axis="y", alpha=0.25); ax.set_axisbelow(True)
    for s in ("top", "right"): ax.spines[s].set_visible(False)
    fig.tight_layout(); fig.savefig(f"{F}/fig_fault_forms.png", bbox_inches="tight"); plt.close(fig)
    print("wrote figures/fig_fault_forms.png")


if __name__ == "__main__":
    main()
