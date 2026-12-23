"""おつかい方式、日条件、代行料・報酬・保守条件を共通のイベント系列で比較する。"""

import argparse
import json
from collections import Counter
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from itertools import product
from math import ceil
from pathlib import Path
from statistics import mean, median
from typing import Iterable

from ..config import SimulationConfig, load_scenario
from ..errand_config import DayProfile, ErrandConfig, load_errand_config
from ..simulation.arrivals import generate_inputs
from ..simulation.errand import ErrandResult, MissReason, simulate_errands
from .errand_finance import monthly_finance
from .output_paths import create_run_dir

BIN_MINUTES = 15
KINDS = ("visitor", "passerby")
COUNT_KEYS = ("requests", "matched", "missed", "on_time", "late", "unfinished", "completed")
MATCHED_STATUSES = ("on_time", "late", "unfinished")
PARTICIPATION_KEYS = ("trips", "willing", "available_among_willing")


def add(counts: Counter, status: str) -> None:
    counts["requests"] += 1
    counts[status] += 1
    counts["matched"] += status != "missed"
    counts["completed"] += status in ("on_time", "late")


def counts_dict(counts: Counter) -> dict:
    return {key: counts[key] for key in COUNT_KEYS}


def ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def average(values: Iterable[float]) -> float | None:
    values = tuple(values)
    return mean(values) if values else None


def daily_range(values: list) -> dict:
    return {"min": min(values), "median": median(values), "max": max(values)}


@dataclass
class Cell:
    counts: Counter
    reasons: Counter

    def summary(self, days: int) -> dict:
        return {
            **counts_dict(self.counts),
            "mean_per_day": {key: self.counts[key] / days for key in COUNT_KEYS},
            "missed_by_reason": {reason.value: self.reasons[reason] for reason in MissReason},
        }


class StudyTotals:
    def __init__(self, base: SimulationConfig, settings: ErrandConfig) -> None:
        self.settings = settings
        locations = sorted({
            place for period in base.periods for place, weight in period.delivery_destinations.items() if weight > 0
        })
        periods = set()
        for period in base.periods:
            start = int(period.start_minute // BIN_MINUTES) * BIN_MINUTES
            periods.update(range(start, ceil(period.end_minute), BIN_MINUTES))
        self.cells = {(at, place): Cell(Counter(), Counter()) for at, place in product(sorted(periods), locations)}
        self.total = Cell(Counter(), Counter())
        self.peak = Cell(Counter(), Counter())
        self.days: list[dict] = []
        self.visitor_waits: list[float] = []
        self.control_waits: list[float] = []
        self.wait_deltas: list[float] = []
        self.kind_counts = {kind: Counter() for kind in KINDS}
        self.participants = {kind: Counter() for kind in KINDS}
        self.predicted: dict[str, list[float]] = {kind: [] for kind in KINDS}
        self.actual: dict[str, list[float]] = {kind: [] for kind in KINDS}
        self.peak_by_place = {place: Cell(Counter(), Counter()) for place in locations}

    def add_day(self, seed: int, result: ErrandResult, control: ErrandResult) -> None:
        daily = Cell(Counter(), Counter())
        daily_peak = Cell(Counter(), Counter())
        for order in result.orders:
            request = order.request
            status = order.status_at(result.end_minute)
            at = int(request.at // BIN_MINUTES) * BIN_MINUTES
            cells = [self.total, daily, self.cells[at, request.destination]]
            if self.settings.peak_start_minute <= request.at < self.settings.peak_end_minute:
                cells.extend((daily_peak, self.peak, self.peak_by_place[request.destination]))
            for cell in cells:
                add(cell.counts, status)
                if order.miss_reason is not None:
                    cell.reasons[order.miss_reason] += 1
            if order.courier is not None:
                kind = order.courier.kind
                self.kind_counts[kind][status] += 1
                assert order.predicted_additional_minutes is not None
                self.predicted[kind].append(order.predicted_additional_minutes)
                actual = order.actual_additional_minutes(result.end_minute)
                if actual is not None:
                    self.actual[kind].append(actual)

        waits = [wait - control.visitor_waits[trip_id] for trip_id, wait in result.visitor_waits.items()]
        self.wait_deltas.extend(waits)
        self.visitor_waits.extend(result.visitor_waits.values())
        self.control_waits.extend(control.visitor_waits.values())
        for kind in KINDS:
            self.participants[kind].update(result.participants[kind])
        self.days.append({
            "seed": seed, **counts_dict(daily.counts),
            "missed_by_reason": {reason.value: daily.reasons[reason] for reason in MissReason},
            "peak_missed": daily_peak.counts["missed"],
            "visitor_kitchen_orders": len(result.visitor_waits),
            "errand_kitchen_orders": result.errand_kitchen_orders,
            "mean_visitor_wait_change_minutes": average(waits),
            "on_time_per_request": ratio(daily.counts["on_time"], daily.counts["requests"]),
            "on_time_per_matched": ratio(daily.counts["on_time"], daily.counts["matched"]),
        })

    def summary(self) -> dict:
        days = len(self.days)
        total = self.total.counts
        return {
            **self.total.summary(days),
            "on_time_per_request": ratio(total["on_time"], total["requests"]),
            "on_time_per_matched": ratio(total["on_time"], total["matched"]),
            "peak": {
                "start_minute": self.settings.peak_start_minute,
                "end_minute": self.settings.peak_end_minute,
                **self.peak.summary(days),
                "by_destination": {
                    place: cell.summary(days) for place, cell in self.peak_by_place.items()
                },
            },
            "by_15_minutes_and_destination": [
                {"start_minute": at, "destination": place, **cell.summary(days)}
                for (at, place), cell in self.cells.items()
            ],
            "by_courier_kind": {
                kind: {
                    "matched": sum(self.kind_counts[kind].values()),
                    "mean_participation_per_day": {
                        key: self.participants[kind][key] / days for key in PARTICIPATION_KEYS
                    },
                    **{status: self.kind_counts[kind][status] for status in MATCHED_STATUSES},
                    "mean_predicted_additional_minutes": average(self.predicted[kind]),
                    "observed_destination_arrivals": len(self.actual[kind]),
                    "mean_actual_additional_minutes": average(self.actual[kind]),
                }
                for kind in KINDS
            },
            "visitor_wait_minutes": {
                "orders": len(self.visitor_waits),
                "without_errands": average(self.control_waits),
                "with_errands": average(self.visitor_waits),
                "mean_paired_change": average(self.wait_deltas),
            },
            "daily_variation": {
                key: daily_range([day[key] for day in self.days])
                for key in ("requests", "matched", "on_time", "completed", "missed", "peak_missed")
            },
            "days": self.days,
        }


def demand_config(
    config: SimulationConfig, settings: ErrandConfig, profile: DayProfile, fee: int,
) -> SimulationConfig:
    multipliers = profile.period_demand_multipliers or (1,) * len(config.periods)
    if len(multipliers) != len(config.periods):
        raise ValueError(f"{profile.name} の期間別倍率数はシナリオの時間帯数に合わせてください")
    level = settings.demand_by_fee.get(str(fee), 1) * profile.demand_multiplier
    return replace(config, periods=tuple(
        replace(period, delivery_orders_per_hour=period.delivery_orders_per_hour * level * multiplier)
        for period, multiplier in zip(config.periods, multipliers)
    ))


def run_study(config: SimulationConfig, settings: ErrandConfig, seeds: range) -> dict:
    if len(seeds) < 2:
        raise ValueError("複数の乱数シードを指定してください")
    config = replace(config, periods=tuple(
        replace(period, passersby_per_hour=0) for period in config.periods
    ))
    results = []
    for profile in settings.profiles:
        for fee, reward in product(settings.fees_yen, settings.rewards_yen):
            case = demand_config(config, settings, profile, fee)
            totals = StudyTotals(config, settings)
            for seed in seeds:
                inputs = generate_inputs(case, seed)
                control = simulate_errands(
                    config, settings, replace(inputs, orders=()), include_passersby=False, seed=seed
                )
                result = simulate_errands(
                    config, settings, inputs, include_passersby=False, reward_yen=reward,
                    profile=profile, seed=seed,
                )
                totals.add_day(seed, result, control)
            summary = totals.summary()
            finance = settings.finance
            projected = Decimal(summary["completed"]) * finance.business_days / len(seeds)
            results.append({
                "profile": profile.name, "include_passersby": False, "fee_yen": fee, "reward_yen": reward,
                **summary,
                "finance": [
                    monthly_finance(
                        finance, projected_completed=projected, fee=fee, reward=reward,
                        payees=payees, maintenance=maintenance, settlement=settlement,
                    )
                    for payees, maintenance, settlement in product(
                        finance.monthly_payees, finance.maintenance_yen, finance.settlements
                    )
                ],
            })
    by_price = {settings.demand_by_fee.get(str(fee), 1) for fee in settings.fees_yen}
    varied_acceptance = len({
        tuple(tuple(band) for band in settings.acceptance_by_reward.get(str(reward), {}).get(
            "visitor", [(settings.extra_time_limit_minutes, settings.visitor.acceptance)]
        ))
        for reward in settings.rewards_yen
    }) > 1
    return {
        "assumptions": "学内実測または店舗の加盟・許諾を前提としない仮想店舗での設定ベースの試算",
        "fee_comparison": "件数条件を固定した比較" if len(by_price) == 1 else "代行料別の設定需要を適用",
        "reward_comparison": "報酬別・追加時間帯別の設定承諾率を適用" if varied_acceptance else "件数条件を固定した比較",
        "monthly_payees_source": "外部入力の仮定値。日をまたぐ個人の識別・人数推定は行わない",
        "monthly_projection": "各シードの1日あたり平均完了件数（期限後も含む）×営業日数",
        "excluded_costs": ["返金", "補償", "保険"],
        "store_name": settings.store_name,
        "store_location": config.store_location,
        "end_minute": config.end_minute,
        "cooking_orders_per_hour": config.cooking_orders_per_hour,
        "periods": [asdict(period) for period in config.periods],
        "settings": asdict(settings),
        "seeds": list(seeds),
        "results": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("scenarios/errand-campus.toml"))
    parser.add_argument("--errand-config", type=Path, default=Path("scenarios/errand.toml"))
    parser.add_argument("--first-seed", type=int, default=42)
    parser.add_argument("--repeats", type=int, default=100)
    parser.add_argument("--output", type=Path, help="出力ファイル。省略時は日付・連番のフォルダに保存")
    args = parser.parse_args()
    try:
        config = load_scenario(args.config)
        settings = load_errand_config(args.errand_config)
        study = run_study(config, settings, range(args.first_seed, args.first_seed + args.repeats))
        output = args.output or create_run_dir() / "errand-study.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(study, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"保存先 {output}")
    except (OSError, TypeError, ValueError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
