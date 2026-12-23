"""Build the Japanese walking-delivery report and its standalone charts from CSV."""

import argparse
import csv
from pathlib import Path
from statistics import mean
from re import findall
from unicodedata import east_asian_width

from matplotlib import pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.colors import ListedColormap
from matplotlib.ticker import PercentFormatter

from .output_paths import latest_output
from .study_plots import _style


BLUE, TEAL, ORANGE, GRAY = "#28578a", "#007d70", "#bd542d", "#657787"
NAMES = {"rokkodai1": "六甲台第1", "rokkodai2": "六甲台第2", "tsurukabuto1": "鶴甲第1", "multi": "複数地点"}


def read(folder, name):
    with (folder / f"{name}.csv").open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def num(row, key):
    return float(row[key]) if row[key] else float("nan")


def value(row, key, digits=1):
    return f"{num(row, key):,.{digits}f}" if row[key] else "算出不可"


def pct(row, key, digits=1):
    return f"{num(row, key):.{digits}%}"


def line(ax, xs, ys, label, color, marker="o"):
    ax.plot(xs, ys, marker=marker, linewidth=1.6, markersize=4, label=label, color=color)


def grid(ax):
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#e2e9ef", linewidth=.7)


def axis_rates(ax):
    ax.yaxis.set_major_formatter(PercentFormatter(1))
    ax.set_ylim(0, 1.04)


def legend(ax, ncols=2):
    ax.legend(loc="best", frameon=False, fontsize=8, ncols=ncols)


def plot_demand(ax, data):
    slots, sales, summary = data["30min"], data["sales-weights"], data["s"]
    rows = [r for r in slots if r["condition"] == "standard"][:-1]
    xs = range(len(rows))
    ax.axvspan(2.5, 6.5, alpha=.07, color=BLUE)
    control = ax.twinx()
    candidates = []
    for date in dict.fromkeys(row["date"] for row in sales):
        candidates.append([num(r, "ordinary_weight") * num(summary["standard"], "ordinary_lunch")
                           for r in sales if r["date"] == date])
    control.fill_between(xs, list(map(min, zip(*candidates))), list(map(max, zip(*candidates))),
                         color=GRAY, alpha=.12)
    line(control, xs, list(map(mean, zip(*candidates))), "通常注文の期待値", GRAY, None)
    line(ax, xs, [num(r, "mean_requests") for r in rows], "配達希望の平均", TEAL)
    alt = [r for r in slots if r["condition"] == "profile-True"][:-1]
    line(ax, xs, [num(r, "mean_requests") for r in alt], "夕方に寄る仮定", ORANGE, None)
    ax.set_xticks(range(0, len(rows), 2), [r["start"] for r in rows[::2]])
    ax.set_ylabel("配達希望（件/30分）")
    control.set_ylabel("通常注文（件/30分）")
    ax.set_ylim(bottom=0)
    control.set_ylim(bottom=0)
    lines = ax.lines + control.lines
    ax.legend(lines, [l.get_label() for l in lines], loc="upper right", frameon=False, fontsize=8)


def plot_people(ax, data):
    rows = data["30min"]
    for condition, key, label, color in (
        ("unlimited", "p95_peak_couriers", "必要同時人数 p95（供給無制限）", TEAL),
        ("unlimited", "mean_peak_couriers", "必要同時人数 平均（同）", BLUE),
        ("standard", "p95_peak_couriers", "実稼働同時人数 p95（登録50）", ORANGE),
    ):
        selected = [r for r in rows if r["condition"] == condition]
        line(ax, range(len(selected)), [num(r, key) for r in selected], label, color)
    ax.set_xticks(range(0, len(selected), 2), [r["start"] for r in selected[::2]])
    ax.set(ylabel="同時稼働（人）", ylim=(0, 5.4))
    legend(ax)


def plot_registration(ax, data):
    rows = [r for r in data["summary"] if r["condition"].startswith("registration-")]
    xs = [num(r, "registered") for r in rows]
    for metric, label, color in (
        ("rate_completed", "配達完了", BLUE), ("rate_within_target", "20分以内", ORANGE),
        ("rate_within_deadline", "30分以内", TEAL),
    ):
        ax.fill_between(xs, [num(r, f"{metric}_ci_low") for r in rows],
                        [num(r, f"{metric}_ci_high") for r in rows], color=color, alpha=.10)
        line(ax, xs, [num(r, metric) for r in rows], label, color)
    ax.axhline(.99, color=GRAY, linestyle=":", linewidth=1)
    axis_rates(ax)
    ax.set(xlabel="登録配達員（人）", ylabel="全利用希望に対する割合", xticks=xs)
    legend(ax)


def plot_campuses(ax, data):
    for (campus, label), color in zip(NAMES.items(), (BLUE, TEAL, ORANGE)):
        rows = [r for r in data["duration-histogram"] if r["condition"] == "standard" and r["campus"] == campus]
        ns = [int(r["count"]) for r in rows]
        counts = []
        cumulative = 0
        for n in ns:
            cumulative += n
            counts.append(cumulative / sum(ns))
        ax.step([int(r["minutes_floor"]) + 1 for r in rows], counts, where="post", label=label, color=color)
    for x in (20, 30):
        ax.axvline(x, color=GRAY, linestyle=":", linewidth=1)
    axis_rates(ax)
    ax.set(xlabel="注文から受渡まで（分、1分刻み）", ylabel="完了した注文の累積割合", xlim=(5, 55))
    legend(ax)


def plot_batch(ax, data):
    s = data["s"]
    rows = [s[f"batch-size-{n}"] for n in (1, 2, 3, 4)]
    xs = range(1, 5)
    ax.bar([x - .16 for x in xs], [num(r, "mean_paid_trips") for r in rows], width=.32,
           label="1日あたりの平均配達回数", color=TEAL)
    ax.bar([x + .16 for x in xs], [num(r, "p95_peak_couriers") for r in rows], width=.32,
           label="最大同時稼働 p95", color=BLUE)
    ax.set(xlabel="配達1回で届ける最大注文数", ylabel="回数 または 人数", xticks=list(xs))
    legend(ax)


def plot_finance(ax, data):
    s = data["s"]
    xs = list(range(4))
    combinations = [(150, 150), (150, 200), (200, 150), (200, 200)]
    for offset, mode, label, color in ((-.17, "elastic", "200円で需要減", TEAL), (.17, "fixed", "需要固定", BLUE)):
        rows = [s[f"price-{fee}-{reward}-{mode}"] for fee, reward in combinations]
        ax.bar([x + offset for x in xs], [num(r, "monthly_balance_yen") / 1000 for r in rows],
               width=.32, color=color, label=label)
    ax.axhline(0, color=GRAY, linewidth=.8)
    ax.set(xticks=xs, xticklabels=[f"{f} / {r}" for f, r in combinations], ylabel="平均月間収支（千円）",
           xlabel="配送料 / 配達1回の報酬（円）")
    legend(ax)


def plot_break_even(ax, data):
    rows = [r for r in data["summary"] if r["condition"].startswith("volume-")]
    xs = [num(r, "monthly_completed") for r in rows]
    line(ax, xs, [num(r, "break_even_monthly_completed") for r in rows], "損益分岐の完了件数", ORANGE)
    line(ax, xs, xs, "試行で完了した件数", BLUE)
    for x, r in zip(xs, rows):
        ax.annotate(f'昼{int(float(r["delivery_lunch"]))}件', (x, x), xytext=(0, 9),
                    textcoords="offset points", ha="center", fontsize=8)
    ax.set(xlabel="試行で完了した件数/月", ylabel="完了件数/月", ylim=(0, None))
    legend(ax)


def plot_burden(ax, data):
    for reward, color in ((150, TEAL), (200, BLUE)):
        for order_count, marker in ((1, "o"), (2, "^"), (3, "s"), (4, "D")):
            rows = [r for r in data["courier-burden"] if r["condition"] == f"short-econ-200-{reward}"
                    and int(r["orders_in_trip"]) == order_count]
            for r in rows:
                ax.scatter(num(r, "bound_minutes"), num(r, "yen_hour_with_inbound"), marker=marker,
                           color=color, s=35 + 2 * order_count)
                offset = {1: (-52, 13), 2: (-57, -13), 3: (10, 7), 4: (13, -9)}[order_count]
                ax.annotate(f"{reward}円・{order_count}件", (num(r, "bound_minutes"), num(r, "yen_hour_with_inbound")),
                            xytext=offset, textcoords="offset points", fontsize=7, color=color,
                            arrowprops={"arrowstyle": "-", "lw": .55, "color": color})
    for campus, label in list(NAMES.items())[:3]:
        r = next(row for row in data["courier-burden"] if row["condition"] == "standard" and row["route"] == campus
                 and row["orders_in_trip"] == "1")
        ax.scatter(num(r, "bound_minutes"), num(r, "yen_hour_with_inbound"), marker="x", color=ORANGE)
        offset = (-12, -13) if campus == "rokkodai2" else (5, 6)
        ax.annotate(label, (num(r, "bound_minutes"), num(r, "yen_hour_with_inbound")),
                    xytext=offset, textcoords="offset points", fontsize=7, color=ORANGE)
    ax.set(xlabel="承諾から最終受渡までの平均拘束（分）", ylabel="移動を含む時間換算（円/時）")
    ax.margins(x=.23, y=.14)


def plot_heatmap(ax, data):
    s = data["s"]
    choices = [
        ("標準・全域", "standard"), ("標準・登録200", "registration-200"),
        ("全域・徒歩25%短縮、登録75", "fast-all-75-10-200"), ("全域・徒歩25%短縮、登録150、需要増", "fast-all-150-30-200"),
        ("六甲台第2のみ・標準", "campus-rokkodai2"), ("六甲台第2・登録20、終日", "pilot-20-10"),
        ("六甲台第2・登録20、昼のみ", "pilot-lunch-20-10"), ("六甲台第2・増量、まとめ4件", "short-econ-200-150"),
        ("六甲台第2・増量、保守0円", "fast-short-30-30-150"),
    ]
    keys = ("completion", "target", "deadline", "ordinary", "balance")
    matrix = [[s[name][f"pass_{k}"] == "True" for k in keys] for _, name in choices]
    zero = data["free"].get(choices[-1][1])
    if zero:
        matrix[-1][-1] = num(zero, "monthly_balance_yen") >= 0
    ax.imshow(matrix, cmap=ListedColormap(["#f7d9ca", "#c7e7de"]), aspect="auto", vmin=0, vmax=1)
    ax.set(xticks=range(5), xticklabels=["完了率", "20分", "30分", "来店影響", "収支"],
           yticks=range(len(choices)), yticklabels=[label for label, _ in choices])
    ax.tick_params(axis="both", length=0, labelsize=8)
    for y, flags in enumerate(matrix):
        for x, flag in enumerate(flags):
            ax.text(x, y, "達成" if flag else "未達", ha="center", va="center", fontsize=8)


CHARTS = {
    "demand": ("30分ごとの注文需要", plot_demand),
    "staffing": ("時間帯別の必要配達員数", plot_people),
    "registration": ("登録人数と配達率", plot_registration),
    "campuses": ("キャンパス別の所要時間分布", plot_campuses),
    "batching": ("まとめ上限と配達回数・同時稼働", plot_batch),
    "finance": ("配送料と配達員報酬による月間収支", plot_finance),
    "break-even": ("月間完了件数と損益分岐点", plot_break_even),
    "burden": ("配達員の拘束と時間換算報酬", plot_burden),
    "heatmap": ("サービス成立条件の達成状況", plot_heatmap),
}


def chart(ax, key, data):
    title, draw = CHARTS[key]
    if key != "heatmap":
        grid(ax)
    draw(ax, data)
    ax.set_title(title, loc="left", fontsize=11, pad=7, color=BLUE)


def write_charts(folder, data):
    directory = folder / "charts"
    directory.mkdir(exist_ok=True)
    for name in CHARTS:
        fig, ax = plt.subplots(figsize=(8, 3.7), layout="constrained")
        chart(ax, name, data)
        fig.savefig(directory / f"{name}.png", dpi=170)
        plt.close(fig)


def page(pdf, no, heading, subtitle):
    fig = plt.figure(figsize=(8.27, 11.69), facecolor="white")
    fig.text(.09, .96, "神戸大学  /  学内徒歩デリバリー", color=TEAL, fontsize=10, va="top")
    fig.text(.09, .918, heading, fontsize=22, va="top", color="#182c3b")
    fig.text(.09, .867, subtitle, color=GRAY, fontsize=9, va="top")
    fig.add_artist(plt.Line2D([.09, .92], [.063, .063], transform=fig.transFigure, linewidth=.75, color="#dbe4e9"))
    fig.text(.09, .044, "バーガーキング  /  自由参加型配達員のシミュレーション", fontsize=8, color=GRAY)
    fig.text(.92, .044, f"{no:02}", fontsize=9, color=GRAY, ha="right")
    return fig


def finish(pdf, fig):
    pdf.savefig(fig)
    plt.close(fig)


def wrap_japanese(text, width):
    line = ""
    current = 0
    for token in findall(r"[A-Za-z0-9][A-Za-z0-9.,/%_:/-]*|.", text):
        size = sum(2 if east_asian_width(ch) in ("F", "W", "A") else 1 for ch in token)
        if current + size > width and line:
            yield line.strip()
            line, current = "", 0
        line += token
        current += size
    if line:
        yield line.strip()


def paragraph(fig, y, text, *, size=10):
    for line_text in wrap_japanese(text, int(2 * 595.44 * .8 / size)):
        fig.text(.09, y, line_text, fontsize=size, va="top")
        y -= .021 if size >= 10 else .017
    return y - .013


def section(fig, y, heading, body):
    fig.text(.09, y, heading, fontsize=11, color=TEAL, va="top", weight="bold")
    y -= .031
    for text in body:
        y = paragraph(fig, y, text)
    return y - .008


def two_charts(pdf, data, no, title, subtitle, first, second, notes):
    fig = page(pdf, no, title, subtitle)
    chart(fig.add_axes([.14, .585, .72, .205]), first, data)
    chart(fig.add_axes([.14, .275, .72, .205]), second, data)
    y = .212
    for text in notes:
        y = paragraph(fig, y, text, size=9)
    finish(pdf, fig)


def write_report(folder, data):
    s = data["s"]
    base = s["standard"]
    solo = s["batch-size-1"]
    unlimited = s["unlimited"]
    short = s["campus-rokkodai2"]
    pilot = s["pilot-20-10"]
    lunch = s["pilot-lunch-20-10"]
    minimum = s["pilot-lunch-10-10"]
    small_pilot = s["pilot-lunch-20-5"]
    fast = s["fast-all-75-10-200"]
    prices = s["price-150-150-elastic"]
    more = s["short-econ-200-150"]
    control = data["run"][0]
    months = int(control["days"]) // int(control["business_days_per_month"])
    base_rate = pct(base, "rate_within_deadline")
    campuses = {r["campus"]: r for r in data["campus"] if r["condition"] == "standard"}
    campus_keys = ("rokkodai1", "rokkodai2", "tsurukabuto1")
    campus_minutes = "、".join(f"{NAMES[key]} {value(campuses[key], 'p50_minutes')}分" for key in campus_keys)
    campus_deadlines = "、".join(pct(campuses[key], "rate_within_deadline") for key in campus_keys)
    walking = "、".join(f"{NAMES[key]} {value(control, f'walk_store_{key}', 0)}分" for key in campus_keys)
    long_route_minimum = num(control, "walk_store_rokkodai1") + num(control, "pickup_minutes") + num(control, "handoff_minutes")
    conditions = [r for r in data["summary"] if r["all_conditions_met"] == "True"]
    operations = [r for r in data["summary"] if all(r[f"pass_{k}"] == "True" for k in ("completion", "target", "deadline", "ordinary"))]
    best_budget = max(operations or [base], key=lambda r: num(r, "monthly_balance_yen"))
    price_threshold = value(base, "required_fee_yen", 0)
    zero_maintenance_passes = [
        data["free"][r["condition"]] for r in operations
        if r["condition"] in data["free"] and num(data["free"][r["condition"]], "monthly_balance_yen") >= 0
    ]
    zero = data["free"].get(best_budget["condition"], best_budget)

    with PdfPages(folder / "report.pdf", metadata={"Title": "神戸大学 学内徒歩デリバリーの成立条件",
                                                  "Subject": "自由参加型配達員のシミュレーション"}) as pdf:
        fig = page(pdf, 1, "徒歩デリバリーの成立条件",
                   f"{control['conditions']}条件・各{control['days']}日・独立{months}営業月  |  設定値に基づく試算")
        statement = f"保守費2万円で全5基準を達成した条件は{len(conditions)}件"
        fig.text(.09, .808, statement, fontsize=19, color=BLUE, va="top")
        y = section(fig, .742, "3キャンパスでの可否と必要人数", [
            "1人の配達員が店舗で商品を受け取り、担当する注文をすべて届けるまでを配達1回と数える。"
            "たとえば3注文をまとめて届けた場合は、注文3件・配達1回。",
            f"標準は登録50人、注文1件の配送料200円、配達1回の報酬150円、調理90食/時、最大2件まとめ。全希望の完了率"
            f"{pct(base, 'rate_completed')}、20分以内{pct(base, 'rate_within_target')}、30分以内{base_rate}。"
            f"通常来店者の待ち増は平均{value(base, 'ordinary_increase_minutes', 2)}分。",
            f"標準の日次は平均{value(base, 'mean_unique_couriers')}実人・{value(base, 'mean_assigned_trips')}延べ人、"
            f"日次95パーセンタイルで各{value(base, 'p95_unique_couriers', 0)}人・{value(base, 'p95_assigned_trips', 0)}回。"
            f"昼の最大同時稼働は平均{value(base, 'lunch_mean_peak_couriers')}人、95パーセンタイル"
            f"{value(base, 'lunch_p95_peak_couriers', 0)}人。供給無制限でも昼は95パーセンタイル"
            f"{value(unlimited, 'lunch_p95_peak_couriers', 0)}人を要する。",
            f"標準の配車と徒歩時間では、登録候補の最大200人で30分以内{pct(s['registration-200'], 'rate_within_deadline')}。"
            "3キャンパスを対象にした場合、登録だけで必要人数を定めることはできない。"
        ])
        y = section(fig, y, "料金・報酬と継続運営", [
            f"各料金に応じて需要が変わる試算では、報酬150円で配送料200円は平均月"
            f"{value(base, 'monthly_balance_yen', 0)}円、150円は{value(prices, 'monthly_balance_yen', 0)}円。"
            f"標準の損益分岐は、件数と配車を固定する計算で配送料約{price_threshold}円。値上げ後の需要は未検証。",
            "配達1回の報酬を200円にすると、標準仮定では引受と時間内配達を改善するが、月次赤字を拡大する。継続参加の可否は、"
            "報酬額と拘束時間を組み合わせた実証で確認する。"
        ])
        section(fig, y, "最小規模の実証", [
            f"六甲台第2の1地点、11:30–13:30、登録20人、調理120食/時、配送料・報酬とも200円、直接配達を候補とする。"
            f"昼の希望は平均{value(lunch, 'mean_requests')}件、同時稼働の95パーセンタイル"
            f"{value(lunch, 'lunch_p95_peak_couriers', 0)}人、平均月赤字{value(lunch, 'subsidy_yen', 0)}円。"
            f"需要をさらに絞ると平均{value(small_pilot, 'mean_requests')}件、同時"
            f"{value(small_pilot, 'lunch_p95_peak_couriers', 0)}人、月赤字{value(small_pilot, 'subsidy_yen', 0)}円。"
            "稼働・承諾・応答・店舗までの移動は楽観仮定。初回の実証でこれらを測る。"
        ])
        finish(pdf, fig)

        two_charts(pdf, data, 2, "需要と時間帯別の配達員数", "10:00–18:00受付  /  18:30まで追跡  /  昼は11:30–13:30",
                   "demand", "staffing", [
            "売上レベル4日分は時間分布のみ。通常注文は昼100件、配達希望は150円で昼10件を標準仮定とし、200円は約56%に縮小した。",
            f"終日型の標準は平均{value(base, 'mean_requests')}件/日、昼限定の同条件は"
            f"{value(s['lunch-only-True'], 'mean_requests')}件/日。終日営業で増える夕方等の需要は仮定に依存する。"
            "常時の店舗待機を伴わない運用でも、昼の成立性を確認してから受付時間を広げる方が検証しやすい。"
        ])
        two_charts(pdf, data, 3, "登録人数と徒歩経路", "登録人数の帯は日を単位とした95%信頼区間",
                   "registration", "campuses", [
            f"店舗からの往路は{walking}。六甲台第1では徒歩・受取・受渡で最低{long_route_minimum:g}分。"
            f"即応・調理120食/時の供給無制限では20分以内{pct(s['ceiling-1'], 'rate_within_target')}、"
            f"30分以内{pct(s['ceiling-1'], 'rate_within_deadline')}。",
            f"全経路が25%短縮し、楽観的供給・登録75人・200円報酬・120食/時なら、全域で20分"
            f"{pct(fast, 'rate_within_target')}、30分{pct(fast, 'rate_within_deadline')}。"
            f"標準条件の六甲台第2限定では各{pct(short, 'rate_within_target')}・{pct(short, 'rate_within_deadline')}。",
            f"標準全域の所要時間中央値は{campus_minutes}。"
            f"30分以内率は全希望に対し同順に{campus_deadlines}。"
        ])
        two_charts(pdf, data, 4, "まとめ配達と配達員報酬", "拘束には承諾後の店舗への移動、受取待ち、配達・受渡を含む",
                   "batching", "burden", [
            f"標準では配達1回あたり平均{value(base, 'orders_per_trip', 2)}件、まとめ配達の割合は{pct(base, 'batch_rate')}。"
            f"直接配達より{value(base, 'trips_saved_per_day', 2)}回/日、配達員への報酬総額を月"
            f"{value(base, 'monthly_rewards_saved_yen', 0)}円削減。月間収支は"
            f"{num(base, 'monthly_balance_yen') - num(solo, 'monthly_balance_yen'):,.0f}円改善。注文は平均"
            f"{value(base, 'mean_order_minutes_added')}分、配達員は1回あたり平均{value(base, 'mean_courier_minutes_added')}分長くなる。",
            f"六甲台第2の増量条件（200円/150円）では{value(more, 'trips_saved_per_day', 2)}回/日、"
            f"配達員への報酬総額を月{value(more, 'monthly_rewards_saved_yen', 0)}円削減。標準（報酬150円）の配達1回にかかる拘束は平均"
            f"{value(base, 'mean_bound')}分、移動込み{value(base, 'mean_yen_hour_with_inbound', 0)}円/時、"
            f"店舗までの移動を除くと{value(base, 'mean_yen_hour_without_inbound', 0)}円/時。",
            f"標準で再参加が可能になった割合は対象となる配達の{pct(base, 'rejoin_rate')}。"
            f"同日2回目以降の引受は延べ人数の{1 - num(base, 'mean_unique_couriers') / num(base, 'mean_assigned_trips'):.1%}。"
        ])
        two_charts(pdf, data, 5, "収支と損益分岐", "月20営業日  /  商品代を除く決済  /  保守費2万円を含む",
                   "finance", "break-even", [
            f"標準の月平均は完了{value(base, 'monthly_completed', 0)}件、報酬が発生した配達{value(base, 'monthly_paid_trips', 0)}回、"
            f"振込実人数{value(base, 'monthly_payees', 0)}人。運営原価は約{value(base, 'cost_per_completed_yen', 0)}円/完了件。"
            f"赤字月は{pct(base, 'loss_month_rate', 0)}。標準の平均月収支95%区間は"
            f"{value(base, 'monthly_balance_yen_ci_low', 0)}〜{value(base, 'monthly_balance_yen_ci_high', 0)}円。",
            f"標準の分岐は月約{value(base, 'break_even_monthly_completed', 0)}件。グラフは完了注文1件あたりの報酬が発生した配達回数と"
            "実人数を各条件の観測値に固定した局所試算。商品代600・800・1,000・1,200円も決済すると手数料が増える。"
        ])

        fig = page(pdf, 6, "成立条件の比較", "各判定はシナリオの点推定  /  95%区間と入力仮定は別に評価")
        chart(fig.add_axes([.42, .475, .49, .325]), "heatmap", data)
        y = section(fig, .426, "保守費による収支の差", [
            f"昼限定・登録10人は20分{pct(minimum, 'rate_within_target')}、30分{pct(minimum, 'rate_within_deadline')}。"
            f"20人への増員で各{pct(lunch, 'rate_within_target')}・{pct(lunch, 'rate_within_deadline')}。"
            f"同条件の終日運用では各{pct(pilot, 'rate_within_target')}・{pct(pilot, 'rate_within_deadline')}。",
            f"収支以外の4基準を満たす試行条件は{len(operations)}件。その中で収支が最も良いのは"
            f"{best_budget['registered']}人登録、報酬{best_budget['reward']}円、"
            f"調理{best_budget['orders_per_hour']}食/時の条件。平均月補助額は{value(best_budget, 'subsidy_yen', 0)}円。",
            f"保守費0円では{len(zero_maintenance_passes)}条件が全基準を達成。"
            f"上記の条件の平均月収支は{num(zero, 'monthly_balance_yen'):+,.0f}円。対象地点は"
            f"{'・'.join(NAMES[d] for d in best_budget['destinations'].split(','))}、"
            f"平均{value(best_budget, 'mean_requests')}希望/日、配送料{best_budget['fee']}円。"
            "運用条件の詳細は集計CSVを参照。"
        ])
        section(fig, y, "厨房と受付の制約", [
            f"同じ来店条件でも調理30食/時は来店者の待ちが平均{value(s['kitchen-30'], 'ordinary_increase_minutes')}分増。"
            f"調理60食/時では{value(s['kitchen-60'], 'ordinary_increase_minutes')}分に抑えられるが、全域の"
            f"30分達成率は{pct(s['kitchen-60'], 'rate_within_deadline')}。"
            f"調理・供給を使う受付制限の30分達成率は全希望で{pct(s['admission-supply'], 'rate_within_deadline')}。",
            f"先に調理する標準では{value(base, 'mean_cooked_unmatched', 2)}件/日が調理済み未成立。"
            f"確保後の調理はこれを防ぎ、30分以内率は{pct(s['cook-after'], 'rate_within_deadline')}。"
            f"配達が来店から移行する仮定では来店の待ち増は{value(s['migration-True'], 'ordinary_increase_minutes', 3)}分。"
        ])
        finish(pdf, fig)

        fig = page(pdf, 7, "入力・比較設計と推定方法", "出典、仮定とモデルの集計規則")
        y = section(fig, .811, "既存資料から使った値", [
            "売上レベルは11/2・11/4・11/5・11/6の30分単位の転記。学食250円引きの影響があるため、"
            "絶対売上や客数に換算せず、レベル0＝0.5、Peak＝7と仮定し、各日を昼4枠の合計で正規化した。",
            "既存アンケート由来は、登録意向22/51、希望額を満たす割合9/22・14/22、配送料200円の需要比79/142、"
            "配達先の重み12:32:10。登録に意向率を重ねず、配達の承諾率は仮定値の範囲で感度分析を行った。",
            f"店舗からの往路は提供値の{walking}。計測条件は未確認。復路・地点間は設定ファイルの仮定。"
            "決済3.6%、振込250円＋0.25%、アカウント200円/実人数、サーバー3,000円/月、保守20,000円/月を採用。"
        ])
        y = section(fig, y, "試行と指標", [
            f"{control['conditions']}条件、各{control['days']}日、シード{control['seed']}開始。独立した20営業日ずつを月とし、"
            "同IDが別日にも配達できる。日初に所在地と稼働枠を再抽選。毎日の注文乱数を各条件で共有した。",
            "配達率は拒否・未確保・未完了を含む全希望を分母とした。時間分布は完了注文。30分超過は観測可能な未完了を含む。"
            "同時稼働は承諾から最終受渡まで。95%区間は日クラスタまたは独立営業月を単位とした近似。"
            "成功が0%・100%のときは希望があった日数でWilson区間を求めた。"
            "区間はシミュレーション誤差であり、現実のパラメータの誤差を表さない。",
            "調理と店舗移動は並行でき、受渡時間の分解は受取開始を決めた側を計上した。受付時は既知の調理キューの見込みを使用。"
            "来店待ちの差は対照と同じ注文の調理完了までを対応づけた。移行では配達需要相当の通常注文を確率的に減らした。"
        ])
        section(fig, y, "成立判定と計上範囲", [
            "完了95%以上、20分90%以上、30分99%以上、来店の平均待ち増2分以内、月収支0円以上。"
            "配送料は完了注文、報酬は観測中に店舗を出発した配達ごとに計上。商品代は立替精算扱い。"
            "補償・保険・食材原価・追加厨房人件費・学生の移動機会費用は未評価。"
        ])
        finish(pdf, fig)

        fig = page(pdf, 8, "今後取得すべき実測データ", "小規模実証で仮定値を置き換える")
        y = section(fig, .811, "需要と厨房", [
            "通常営業日の曜日・授業時間別に30分枠の来店注文数、注文件数ごとの食数、注文時刻、調理開始・終了、受取時間、"
            "実際の並行処理数を記録する。学食の値引き、休講、天候も併記する。",
            "配送料150円と200円で表示人数・希望・受付・購入を区別する。新規注文と来店からの移行、昼と夕方の比率、"
            "キャンパス別の注文比率も記録する。"
        ])
        y = section(fig, y, "徒歩経路と配達員", [
            "店舗・各受渡地点間を往復計測する。坂、交差点、入構制約、建物入口、到着から受渡までの時間、"
            "荷物数と天候によるばらつきを記録する。",
            "登録から稼働可能、通知、応答、承諾、店舗着、受取、最終受渡、再参加まで同意済みの匿名IDで記録する。"
            "配達1回の報酬として150・200円を提示し、行き先・追加拘束・まとめ件数ごとに承諾と辞退を測る。",
            "単発参加者と同日・翌日以降の再参加者を区別する。参加意向から実登録への転換率と、"
            "複数週にわたり稼働可能率を維持できるかを確認する。"
        ])
        y = section(fig, y, "費用、顧客体験と評価", [
            "決済・振込の実請求、月の振込実人数、返金・欠品・補償、保守工数、包装、受渡場所対応、厨房への追加負担を計測する。",
            "基準の昼枠で15/20/30分内の率を全希望から追跡し、拒否、承諾後の遅延、調理済み未成立、通常来店の待ちを記録する。"
            "夕方と長距離地点は、徒歩時間・応答分布と追加費用が分かってから同じ尺度で再評価する。"
        ])
        section(fig, y, "参照先", [
            "入力は scenarios/volunteer-courier.toml（既存分析からの売上レベル転記を含む）と費用設定 errand.toml。"
            "試行条件、全結果、図表、実行手順はリポジトリに収録。"
        ])
        finish(pdf, fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, help="分析結果のフォルダ。省略時は最新の徒歩配達の結果")
    parser.add_argument("--font", type=Path, help="Japanese font (.ttf or .ttc)")
    args = parser.parse_args()
    _style(args.font)
    plt.rcParams["pdf.fonttype"] = 42
    names = ("summary", "campus", "30min", "sales-weights", "duration-histogram", "courier-burden", "run", "finance-summary")
    try:
        results = args.results or latest_output("tables/run.csv").parent.parent
        tables = results / "tables" if (results / "tables").is_dir() else results
        data = {name: read(tables, name) for name in names}
    except OSError as error:
        parser.error(str(error))
    data["s"] = {row["condition"]: row for row in data["summary"]}
    data["free"] = {row["condition"]: row for row in data["finance-summary"]
                    if num(row, "maintenance_yen") == 0 and num(row, "product_yen") == 0}
    write_charts(results, data)
    write_report(results, data)
    print(f"保存先 {results}")


if __name__ == "__main__":
    main()
