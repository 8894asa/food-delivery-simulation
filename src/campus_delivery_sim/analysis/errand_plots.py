"""おつかい比較のJSONから、時間帯別の受付結果と料金別の損益分岐を描く。"""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from .output_paths import latest_output
from .study_plots import BLUE, GRID, ORANGE, TEAL, _style, plt

MODE_LABELS = {False: "来店者のみ", True: "通行人も参加"}


def plot_time(results: list[dict], destination: Path) -> None:
    fig, panels = plt.subplots(
        len(results), 1, sharex=True, sharey=True, squeeze=False,
        figsize=(9, 6), layout="constrained",
    )
    axes = panels[:, 0]
    case = results[0]
    fig.suptitle(
        "15分帯別の利用希望・期限内完了・逃した需要\n"
        f"{case['profile']}・代行料{case['fee_yen']}円・報酬{case['reward_yen']}円（仮定）"
    )
    for axis, result in zip(axes, results):
        by_time = defaultdict(Counter)
        for row in result["by_15_minutes_and_destination"]:
            by_time[row["start_minute"]].update(row["mean_per_day"])
        starts = sorted(by_time)
        axis.set_title(MODE_LABELS[result["include_passersby"]], loc="left")
        axis.set_axisbelow(True)
        axis.grid(axis="y", color=GRID)
        for index, (key, color, label) in enumerate((
            ("requests", BLUE, "利用希望"), ("on_time", TEAL, "期限内完了"), ("missed", ORANGE, "逃した需要"),
        )):
            axis.bar([at + (index - 1) * 4 for at in starts], [by_time[at][key] for at in starts],
                     width=3.8, color=color, label=label)
        axis.set_ylabel("日平均件数")
        axis.set_xticks(starts, [f"{at}–{at + 15}" for at in starts])
    axes[0].legend(frameon=False, ncol=3)
    axes[-1].set_xlabel("利用希望が発生した時間帯（開始からの分）")
    fig.savefig(destination, dpi=165)
    plt.close(fig)


def plot_finance(results: list[dict], destination: Path) -> None:
    modes = sorted({row["include_passersby"] for row in results})
    fig, panels = plt.subplots(
        1, len(modes), sharey=True, squeeze=False, figsize=(10, 5.4), layout="constrained",
    )
    axes = panels[0]
    finance = results[0]["finance"]
    settlement = finance[0]["settlement"]
    payees = finance[0]["assumed_monthly_payees"]
    settlement_label = "商品代別決済" if settlement == "fee-only" else "商品代も一括決済"
    first = results[0]
    fig.suptitle(
        "料金別の想定完了件数と損益分岐件数\n"
        f"{first['profile']}・報酬{first['reward_yen']}円・{settlement_label}・振込対象{payees}人（仮定）"
    )
    for include, axis in zip(modes, axes):
        mode = sorted((row for row in results if row["include_passersby"] == include), key=lambda row: row["fee_yen"])
        cases = [[case for case in row["finance"] if (
            case["settlement"] == settlement and case["assumed_monthly_payees"] == payees
        )] for row in mode]
        positions = list(range(len(mode)))
        axis.bar(positions, [options[0]["monthly_completed_projection"] for options in cases],
                 width=0.48, color=TEAL, label="想定完了件数")
        for index, maintenance in enumerate(sorted({case["maintenance_yen"] for case in cases[0]})):
            thresholds = [
                next(case["break_even_monthly_completed"] for case in options if case["maintenance_yen"] == maintenance)
                for options in cases
            ]
            color = (ORANGE, BLUE)[index % 2]
            axis.plot(positions, [value if value is not None else float("nan") for value in thresholds],
                      marker=("o", "s", "^", "D")[index % 4], color=color,
                      label=f"損益分岐（保守 {maintenance:,.0f}円）")
            for position, threshold in zip(positions, thresholds):
                if threshold is None:
                    axis.text(position, 0.97 - 0.07 * index, "分岐なし", transform=axis.get_xaxis_transform(),
                              ha="center", va="top", color=color, fontsize=9)
        axis.set_title(MODE_LABELS[include], loc="left")
        axis.set_xlabel("代行料（円）")
        axis.set_xticks(positions, [row["fee_yen"] for row in mode])
        axis.set_axisbelow(True)
        axis.grid(axis="y", color=GRID)
    axes[0].set_ylabel("月間件数")
    axes[0].legend(frameon=False)
    fig.savefig(destination, dpi=165)
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="分析結果のJSON。省略時は最新の該当結果")
    parser.add_argument("--font", type=Path, help="任意の日本語フォントファイル")
    parser.add_argument("--profile", help="描画する日条件。省略時は最初の日条件")
    parser.add_argument("--reward", type=int, help="描画する報酬（円）。省略時は最初の報酬")
    parser.add_argument("--fee", type=int, help="時間帯別の図に使う代行料（円）。省略時は250円を優先")
    args = parser.parse_args()
    try:
        source = args.input or latest_output("errand-study.json")
        study = json.loads(source.read_text(encoding="utf-8"))
        first = study["results"][0]
        profile = first["profile"] if args.profile is None else args.profile
        reward = first["reward_yen"] if args.reward is None else args.reward
        results = [row for row in study["results"] if row["profile"] == profile and row["reward_yen"] == reward]
        if not results:
            raise ValueError("指定した日条件・報酬の組み合わせがありません")
        fees = {row["fee_yen"] for row in results}
        fee = args.fee if args.fee is not None else (250 if 250 in fees else results[0]["fee_yen"])
        if fee not in fees:
            raise ValueError("指定した代行料がありません")
        _style(args.font)
        plot_time([row for row in results if row["fee_yen"] == fee], source.with_name("errand-by-time.png"))
        plot_finance(results, source.with_name("errand-break-even.png"))
        print(f"保存先 {source.parent}")
    except (OSError, ValueError, KeyError, IndexError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
