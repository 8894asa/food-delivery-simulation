"""保存された比較試行の集計から、配達完了率と待ち時間のグラフを作る。"""

import argparse
import json
from math import isfinite
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

from matplotlib import font_manager, pyplot as plt
from matplotlib.ticker import PercentFormatter, StrMethodFormatter

from .output_paths import latest_output

INK = "#16243a"
MUTED = "#4d6177"
GRID = "#dce5ef"
TEAL = "#117665"
BLUE = "#345c9c"
ORANGE = "#b55b25"


def _style(font_path: Path | None) -> None:
    if font_path is None:
        font_path = next((path for path in (
            Path("/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
            Path("C:/Windows/Fonts/meiryo.ttc"),
        ) if path.is_file()), None)
    if font_path is not None:
        font_manager.fontManager.addfont(str(font_path))
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=font_path).get_name()
    else:
        plt.rcParams["font.family"] = ["Noto Sans CJK JP", "IPAexGothic", "DejaVu Sans"]

    plt.rcParams.update({
        "font.size": 10.5, "text.color": INK, "axes.labelcolor": INK, "axes.titlecolor": INK,
        "xtick.color": MUTED, "ytick.color": MUTED, "axes.spines.top": False,
        "axes.spines.right": False, "axes.spines.left": False, "axes.edgecolor": GRID,
        "figure.facecolor": "white", "savefig.facecolor": "white", "axes.unicode_minus": False,
    })


def _title(fig, title: str, subtitle: str) -> None:
    fig.text(0.09, 0.956, title, fontsize=20, va="top")
    fig.text(0.09, 0.885, subtitle, fontsize=10, color=MUTED, va="top")


def plot_traffic(study: dict, destination: Path) -> None:
    fig, (detail, high) = plt.subplots(1, 2, figsize=(11.2, 5.7), sharey=True,
                                       gridspec_kw={"width_ratios": (1.6, 1)})
    fig.subplots_adjust(left=0.09, right=0.97, top=0.73, bottom=0.19, wspace=0.17)
    close, end = study["closing_minute"], study["end_minute"]
    demand = " → ".join(f"{p['delivery_orders_per_hour']:g}" for p in study["demand_periods"])
    visitors = " → ".join(f"{p['visitors_per_hour']:g}" for p in study["demand_periods"])
    _title(fig, "通行人を何人確保すると配達が成立するか",
           f"固定条件：配達注文 {demand} 件/時、来店 {visitors} 人/時、調理 {study['cooking_orders_per_hour']:g} 件/時 ・ 各点 {study['repeats']} 試行")
    target = study["target"]
    for axis, rows, title in (
        (detail, [row for row in study["sweep"] if row["passersby_per_hour"] <= 120], "必要人数付近"),
        (high, [row for row in study["sweep"] if row["passersby_per_hour"] >= 120], "さらに通行人を増やした場合"),
    ):
        rates = [row["passersby_per_hour"] for row in rows]
        axis.set_axisbelow(True)
        axis.grid(axis="y", color=GRID, linewidth=0.8)
        axis.axhline(target, color=ORANGE, linestyle=(0, (4, 3)), linewidth=1.35, label="目標 95%")
        series = [row["continue_to_end"] for row in rows]
        axis.fill_between(rates, [s["ci_low"] for s in series], [s["ci_high"] for s in series], color=TEAL, alpha=0.16)
        axis.plot(rates, [s["completion_rate"] for s in series], color=TEAL, linewidth=2.2,
                  marker="o", markersize=3.8, label=f"{end:g}分まで通行")
        axis.set_title(title, loc="left", fontsize=12, pad=8)
        axis.set_xlabel("通行量（人/時）")
        axis.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
        axis.xaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))

    floor = min(row["continue_to_end"]["ci_low"] for row in study["sweep"])
    detail.set_ylim(max(0, min(0.78, floor - 0.017)), 1.008)
    detail.set(xlim=(-1, 122), xticks=(0, 15, 30, 45, 60, 90, 120), ylabel="観測終了までの配達完了率")
    high.set(xlim=(100, 1540), xticks=(120, 360, 600, 1000, 1500))
    threshold = study["threshold_ci_lower"]
    if threshold is not None and threshold <= 120:
        row = next(row for row in study["sweep"] if row["passersby_per_hour"] == threshold)
        value = row["continue_to_end"]["completion_rate"]
        detail.scatter([threshold], [value], s=55, color=TEAL, edgecolors="white", linewidths=1.25, zorder=5)
        detail.annotate(f"{threshold}人/時\n区間下限も95%以上", xy=(threshold, value), xytext=(threshold + 10, target - 0.025),
                        color=TEAL, fontsize=10, va="center", arrowprops={"arrowstyle": "-", "color": TEAL, "lw": 1})

    handles, labels = detail.get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper left", bbox_to_anchor=(0.083, 0.845), ncol=2, frameon=False)
    fig.text(0.09, 0.052, f"注文と来店の受付は {close:g} 分で終了。帯は試行間のばらつきに基づく95%信頼区間。",
             color=MUTED, fontsize=9)
    fig.savefig(destination, dpi=165)
    plt.close(fig)


def plot_wait(study: dict, destination: Path) -> None:
    data = study["waiting"]
    cohorts = data["by_15_minutes"]
    cap = data["followup_minutes"]
    starts = [row["start_minute"] for row in cohorts]
    widths = [row["end_minute"] - row["start_minute"] for row in cohorts]
    centers = [start + width / 2 for start, width in zip(starts, widths)]
    end = cohorts[-1]["end_minute"]
    fig, (elapsed, completion) = plt.subplots(2, 1, figsize=(11.2, 7.0), sharex=True,
                                              gridspec_kw={"height_ratios": (1.7, 1)})
    fig.subplots_adjust(left=0.09, right=0.97, top=0.745, bottom=0.145, hspace=0.38)
    _title(fig, "同じ需要・通行量で、待ち時間はどう変わるか",
           f"固定条件：配達注文 {data['delivery_orders_per_hour']:g} 件/時、来店 {data['visitors_per_hour']:g} 人/時、"
           f"通行人 {data['passersby_per_hour']:g} 人/時、調理 {study['cooking_orders_per_hour']:g} 件/時")
    totals = [0.0] * len(cohorts)
    for key, color, label in (
        ("mean_before_ready", BLUE, "受付 → 調理完了"),
        ("mean_awaiting_courier", ORANGE, "調理完了 → 引受"),
        ("mean_after_assignment", TEAL, "引受 → 受渡"),
    ):
        values = [row[key] or 0 for row in cohorts]
        elapsed.bar(centers, values, width=[width * 0.74 for width in widths], bottom=totals,
                    color=color, label=label)
        totals = [previous + current for previous, current in zip(totals, values)]
    for center, total, row in zip(centers, totals, cohorts):
        if row["orders"]:
            elapsed.text(center, total + 0.5, f"{total:.1f}", ha="center", va="bottom", fontsize=10)
    elapsed.set_ylabel(f"{cap}分までの平均経過（分）")
    elapsed.set_ylim(0, min(cap + 2, max(totals) + 4))
    handles, labels = elapsed.get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper left", bbox_to_anchor=(0.083, 0.842), ncol=3, frameon=False)

    fractions = [row["completed_in_window"] / row["orders"] if row["orders"] else float("nan") for row in cohorts]
    completion.plot(centers, fractions, color=TEAL, linewidth=2.4, marker="o", markersize=5)
    completion.set_ylabel(f"{cap}分以内の配達完了率")
    completion.set_xlabel("注文を受け付けた時間（開始からの分）")
    completion.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    minimum = min((fraction for fraction in fractions if isfinite(fraction)), default=0.7)
    completion.set(xticks=[*starts, end], xlim=(0, end), ylim=(max(0, min(0.70, minimum - 0.05)), 1.02))
    for axis in (elapsed, completion):
        axis.set_axisbelow(True)
        axis.grid(axis="y", color=GRID, linewidth=0.8)
    fig.text(0.09, 0.048, f"各注文を受付から{cap}分間追跡。未完了の注文も含む。受付は{end:g}分で終了し、通行は{study['end_minute']:g}分まで続く。",
             color=MUTED, fontsize=9)
    fig.savefig(destination, dpi=165)
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="分析結果のJSON。省略時は最新の該当結果")
    parser.add_argument("--font", type=Path, help="任意の日本語フォントファイル")
    args = parser.parse_args()
    try:
        source = args.input or latest_output("study.json")
        study = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    _style(args.font)
    plot_traffic(study, source.with_name("traffic-completion.png"))
    plot_wait(study, source.with_name("waiting-by-time.png"))
    print(f"保存先 {source.parent}")


if __name__ == "__main__":
    main()
