"""配達需要を固定した通行量比較と、受付時間帯別の所要時間を集計する。"""

import argparse
import json
from collections import defaultdict
from dataclasses import dataclass, replace
from math import ceil, sqrt
from pathlib import Path
from statistics import fmean, stdev

from ..config import SimulationConfig, TrafficPeriod, load_scenario
from ..models.order import DeliveryRequest
from ..simulation.arrivals import generate_inputs
from ..simulation.engine import simulate
from .output_paths import create_run_dir

TRAFFIC_LEVELS = (*range(5, 26, 5), 26, 27, 28, 29, *range(30, 70, 5), 75, 90, 105, 120, 150, 180, 240, 360, 600, 1000, 1500)
TARGET = 0.95
FOLLOWUP_MINUTES = 30
COHORT_MINUTES = 15


def _traffic_config(config: SimulationConfig, rate: float) -> SimulationConfig:
    periods = tuple(replace(period, passersby_per_hour=rate) for period in config.periods)
    return replace(config, periods=periods)


def _evaluate(config: SimulationConfig, closing: float, repeats: int, first_seed: int = 0) -> dict:
    volumes = []
    completions = []
    late_undelivered = 0
    for seed in range(first_seed, first_seed + repeats):
        result = simulate(config, generate_inputs(config, seed), "with-passersby", seed)
        completed = 0
        for state in result.orders:
            if state.delivery is not None and state.delivery.delivered_at <= config.end_minute:
                completed += 1
            elif state.ready_at > closing:
                late_undelivered += 1
        volumes.append(len(result.orders))
        completions.append(completed)

    total = sum(volumes)
    rate = sum(completions) / total
    # 注文を独立とはみなさず、試行を単位とする比率推定量の標準誤差を使う。
    residuals = [completed - rate * volume for completed, volume in zip(completions, volumes)]
    margin = 1.96 * stdev(residuals) / (sqrt(repeats) * fmean(volumes))
    return {
        "orders": total, "completed": sum(completions), "completion_rate": rate,
        "ci_low": max(0.0, rate - margin), "ci_high": min(1.0, rate + margin),
        "undelivered_ready_after_closing": late_undelivered,
    }


def _constant_config(config: SimulationConfig, closing: float, passerby_rate: float) -> SimulationConfig:
    fields = (
        ("delivery_orders_per_hour", "delivery_destinations"),
        ("visitors_per_hour", "visitor_destinations"),
        ("passersby_per_hour", "passerby_destinations"),
    )
    constant = {}
    for rate_name, weights_name in fields:
        weights = defaultdict(float)
        volume = 0.0
        for period in config.periods:
            if period.start_minute >= closing:
                break
            rate = passerby_rate if rate_name == "passersby_per_hour" else getattr(period, rate_name)
            expected = rate * (period.end_minute - period.start_minute) / 60
            volume += expected
            distribution = getattr(period, weights_name)
            if expected:
                for destination, weight in distribution.items():
                    weights[destination] += expected * weight / sum(distribution.values())
        constant[rate_name] = passerby_rate if rate_name == "passersby_per_hour" else volume * 60 / closing
        constant[weights_name] = dict(weights)

    active = TrafficPeriod(start_minute=0, end_minute=closing, **constant)
    return replace(config, periods=(active,))


@dataclass
class WaitCohort:
    orders: int = 0
    before_ready: float = 0
    awaiting_courier: float = 0
    after_assignment: float = 0
    completed_in_window: int = 0

    def add(self, request: DeliveryRequest, ready: float, assigned: float | None, delivered: float | None) -> None:
        ready_elapsed, assigned_elapsed, delivered_elapsed = (
            min(at - request.at, FOLLOWUP_MINUTES) if at is not None else FOLLOWUP_MINUTES
            for at in (ready, assigned, delivered)
        )
        self.orders += 1
        self.before_ready += ready_elapsed
        self.awaiting_courier += assigned_elapsed - ready_elapsed
        self.after_assignment += delivered_elapsed - assigned_elapsed
        self.completed_in_window += delivered is not None and delivered - request.at <= FOLLOWUP_MINUTES

    def summary(self, start: int, end: float) -> dict:
        return {
            "start_minute": start, "end_minute": end, "orders": self.orders,
            "mean_before_ready": self.before_ready / self.orders if self.orders else None,
            "mean_awaiting_courier": self.awaiting_courier / self.orders if self.orders else None,
            "mean_after_assignment": self.after_assignment / self.orders if self.orders else None,
            "mean_total": (self.before_ready + self.awaiting_courier + self.after_assignment) / self.orders if self.orders else None,
            "completed_in_window": self.completed_in_window,
        }


def _waiting_study(config: SimulationConfig, cohort_end: float, repeats: int) -> dict:
    cohorts = {width: defaultdict(WaitCohort) for width in (COHORT_MINUTES, 60)}
    for seed in range(repeats):
        result = simulate(config, generate_inputs(config, seed), "with-passersby", seed)
        for state in result.orders:
            if state.request.at >= cohort_end:
                continue
            delivered = state.delivery.delivered_at if state.delivery is not None else None
            for width, series in cohorts.items():
                index = int(state.request.at // width) * width
                series[index].add(state.request, state.ready_at, state.assigned_at, delivered)

    return {
        "delivery_orders_per_hour": config.periods[0].delivery_orders_per_hour,
        "visitors_per_hour": config.periods[0].visitors_per_hour,
        "passersby_per_hour": config.periods[0].passersby_per_hour,
        "followup_minutes": FOLLOWUP_MINUTES,
        "by_15_minutes": [cohorts[COHORT_MINUTES][start].summary(start, min(start + COHORT_MINUTES, cohort_end))
                          for start in range(0, ceil(cohort_end), COHORT_MINUTES)],
        "by_hour": [cohorts[60][start].summary(start, min(start + 60, cohort_end))
                    for start in range(0, ceil(cohort_end), 60)],
    }


def run_study(config: SimulationConfig, repeats: int) -> dict:
    demand_periods = [period for period in config.periods if period.delivery_orders_per_hour or period.visitors_per_hour]
    closing = demand_periods[-1].end_minute
    if config.end_minute - closing < FOLLOWUP_MINUTES:
        raise ValueError("注文受付終了後に少なくとも30分の観測時間が必要です")
    original = _evaluate(config, closing, repeats)
    sweep = [
        {
            "passersby_per_hour": rate,
            "continue_to_end": _evaluate(_traffic_config(config, rate), closing, repeats),
        }
        for rate in TRAFFIC_LEVELS
    ]
    estimate = next((row["passersby_per_hour"] for row in sweep if row["continue_to_end"]["completion_rate"] >= TARGET), None)
    conservative = next((row["passersby_per_hour"] for row in sweep if row["continue_to_end"]["ci_low"] >= TARGET), None)
    fixed_rate = conservative if conservative is not None else TRAFFIC_LEVELS[-1]
    validation = None
    if conservative is not None:
        validation = {
            "passersby_per_hour": conservative, "repeats": repeats * 2, "first_seed": repeats,
            **_evaluate(_traffic_config(config, conservative), closing, repeats * 2, first_seed=repeats),
        }
    return {
        "repeats": repeats, "target": TARGET, "closing_minute": closing, "end_minute": config.end_minute,
        "cooking_orders_per_hour": config.cooking_orders_per_hour,
        "demand_periods": [{"delivery_orders_per_hour": p.delivery_orders_per_hour,
                            "visitors_per_hour": p.visitors_per_hour, "start_minute": p.start_minute,
                            "end_minute": p.end_minute} for p in demand_periods],
        "original_scenario": original, "sweep": sweep, "threshold": estimate,
        "threshold_ci_lower": conservative, "threshold_validation": validation,
        "waiting": _waiting_study(_constant_config(config, closing, fixed_rate), closing, repeats),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("scenarios/campus.toml"))
    parser.add_argument("--output", type=Path, help="出力ファイル。省略時は日付・連番のフォルダに保存")
    parser.add_argument("--repeats", type=int, default=500)
    args = parser.parse_args()
    if args.repeats < 2:
        parser.error("--repeats は2以上にしてください")
    try:
        config = load_scenario(args.config)
        if not config.periods or not any(period.delivery_orders_per_hour for period in config.periods):
            raise ValueError("配達注文の発生する時間帯が必要です")
        study = run_study(config, args.repeats)
        output = args.output or create_run_dir() / "study.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(study, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"保存先 {output}")
    except (OSError, TypeError, ValueError, KeyError, ZeroDivisionError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
