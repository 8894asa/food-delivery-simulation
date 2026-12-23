"""Run the registered walking-courier study and write its CSV deliverables."""

import argparse
import csv
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from itertools import product
from pathlib import Path
from statistics import mean

from ..simulation.volunteer import VolunteerDay
from ..volunteer_config import load_settings
from .output_paths import create_run_dir
from .volunteer_demand import arrivals, weights
from .volunteer_finance import month_finance
from .volunteer_metrics import Aggregate, columns, interval, paid, percentile, slice_day


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def conditions(settings):
    base = settings.base
    study = settings.study
    optimistic = study["optimistic"]
    yield base
    yield replace(base, name="unlimited", registered=None)
    yield replace(base, name="unlimited-direct", registered=None, max_batch=1, batch_wait=0)
    yield replace(base, name="optimistic", **optimistic)
    yield replace(base, name="pessimistic", **study["pessimistic"])
    yield replace(base, name="control", delivery_lunch=0)
    factors = (
        ("registration", "registered", study["registration"]),
        ("ordinary", "ordinary_lunch", study["ordinary"]),
        ("volume", "delivery_lunch", study["delivery"]),
        ("kitchen", "orders_per_hour", study["capacities"]),
        ("walk", "walk_scale", study["walk_scale"]),
        ("batch-size", "max_batch", study["batch_sizes"]),
        ("batch-wait", "batch_wait", study["batch_waits"]),
        ("extra", "extra", study["extra"]),
        ("cook", "cook", ("before", "after")),
        ("admission", "admission", ("none", "estimate", "supply")),
        ("stations", "parallel", (1, 2, 4)),
        ("variation", "duration_cv", (0, .25, .5)),
        ("migration", "migration", (False, True)),
        ("profile", "alternative_profile", (False, True)),
        ("lunch-only", "lunch_only", (True,)),
        ("rejoin", "rejoin", (.15, .5, .8)),
        ("trip-cap", "max_trips", (1, 3, 5)),
        ("response", "response_scale", (.5, 1, 2)),
        ("inbound", "inbound_scale", (.5, 1, 1.5)),
        ("available", "availability_scale", (.5, 1, 1.6)),
        ("accept", "acceptance_scale", (.65, 1, 1.35)),
    )
    for prefix, key, values in factors:
        for value in values:
            yield replace(base, name=f"{prefix}-{value}", **{key: value})
    for fee, reward, fixed in product(study["fees"], study["rewards"], (False, True)):
        yield replace(base, name=f"price-{fee}-{reward}-{'fixed' if fixed else 'elastic'}",
                      fee=fee, reward=reward, fixed_demand=fixed)
    # Full scope: best-case staffing, isolated lower bound and volume/capacity interactions.
    for walk in study["walk_scale"]:
        yield replace(base, name=f"ceiling-{walk}", registered=None, max_batch=1, batch_wait=0,
                      walk_scale=walk, orders_per_hour=max(study["capacities"]))
    for cooking, ordinary in product(study["capacities"], study["ordinary"]):
        yield replace(base, name=f"load-{cooking}-{ordinary}", orders_per_hour=cooking, ordinary_lunch=ordinary)
    # Refine around the short route and compare coverage, staffing, and shop load together.
    short = ("rokkodai2",)
    for site in base.destinations:
        yield replace(base, name=f"campus-{site}", destinations=(site,))
    for n, volume in product(study["registration"], (10, 20, 30)):
        yield replace(base, name=f"pilot-{n}-{volume}", registered=n, delivery_lunch=volume, reward=200,
                      destinations=short, orders_per_hour=120, max_batch=1, batch_wait=0, **optimistic)
    for rate, volume, mode in product((90, 120), (10, 20, 30), ("none", "supply")):
        yield replace(base, name=f"short-{rate}-{volume}-{mode}", destinations=short, orders_per_hour=rate,
                      delivery_lunch=volume, admission=mode, max_batch=3)
    for n, volume, scope in product((30, 75, 150), (10, 30), ("all", "short")):
        for reward in study["rewards"]:
            yield replace(base, name=f"fast-{scope}-{n}-{volume}-{reward}", registered=n, delivery_lunch=volume,
                          reward=reward, destinations=short if scope == "short" else base.destinations,
                          orders_per_hour=120, walk_scale=.75, **optimistic)
    for wait, capacity, extra in product((2, 5, 10), (2, 3, 4), (3, 5, 10)):
        yield replace(base, name=f"batch-{capacity}-{wait}-{extra}", destinations=short, max_batch=capacity,
                      batch_wait=wait, extra=extra, delivery_lunch=30, orders_per_hour=120)
    for fee, reward in product(study["fees"], study["rewards"]):
        for size in (1, 4):
            suffix = "-direct" if size == 1 else ""
            yield replace(base, name=f"short-econ-{fee}-{reward}{suffix}", destinations=short, fee=fee,
                          reward=reward, delivery_lunch=30, orders_per_hour=120, max_batch=size,
                          batch_wait=0 if size == 1 else 5, extra=5)
    for n, volume in product((10, 20, 30), (5, 10)):
        yield replace(base, name=f"pilot-lunch-{n}-{volume}", registered=n, delivery_lunch=volume, reward=200,
                      destinations=short, orders_per_hour=120, max_batch=1, batch_wait=0, lunch_only=True,
                      **optimistic)


def clock(service, offset):
    hour, minute = map(int, service["opening"].split(":"))
    total = hour * 60 + minute + offset
    return f"{total // 60:02}:{total % 60:02}"


def participant_metrics(records, prefix):
    return {
        f"{prefix}_unique_couriers": len(records),
        **{
            f"{prefix}_{key}_{suffix}": stat([r[key] for r in records.values()])
            for key in ("trips", "orders", "reward_yen")
            for suffix, stat in (("mean", lambda v: mean(v) if v else None),
                                 ("p50", lambda v: percentile(v, .5)),
                                 ("p90", lambda v: percentile(v, .9)))
        },
    }


def evaluate(job):
    settings, c, first_seed, trials = job
    cutoff = settings.service["observe_until"]
    overall = Aggregate()
    slots = [Aggregate() for _ in range(settings.slots)]
    campuses = {d: Aggregate() for d in c.destinations}
    histogram = defaultdict(Counter)
    daily, monthly, employee = [], [], []
    burden = defaultdict(list)
    lunch_people = []
    waits = []
    monthly_records = defaultdict(Counter)
    month_completed = 0
    month_days = settings.finance.business_days
    for index in range(trials):
        seed = first_seed + index
        ordinary, requests, date = arrivals(settings, c, seed)
        day = VolunteerDay(settings, c, seed, index).run(ordinary, requests)
        measurement = slice_day(day.orders, day.trips, day.trips, 0, cutoff, max(day.availability), settings, c)
        overall.add(measurement)
        counts, _ = measurement
        pair_wait = mean([a - b for a, b in zip(day.ordinary_waits, day.paired_control_waits, strict=True)]) if day.ordinary_waits else 0
        waits.append(pair_wait)
        paid_records = defaultdict(Counter)
        minute_orders = defaultdict(list)
        campus_orders = defaultdict(list)
        slot_trips = defaultdict(list)
        active_trips = defaultdict(list)
        campus_trips = defaultdict(list)
        for order in day.orders:
            minute_orders[int(order.at // 30)].append(order)
            campus_orders[order.destination].append(order)
            if order.handoff is not None:
                histogram[order.destination][int(order.handoff - order.at)] += 1
        for trip in day.trips:
            slot_trips[min(settings.slots - 1, int(trip.assigned // 30))].append(trip)
            stop = min(trip.finish, cutoff) if trip.handoffs else cutoff
            for slot in range(int(trip.assigned // 30), min(settings.slots, int(stop // 30) + 1)):
                if trip.assigned < stop and slot * 30 < stop:
                    active_trips[slot].append(trip)
            for destination in {o.destination for o in trip.orders}:
                campus_trips[destination].append(trip)
            if not paid(trip, cutoff):
                continue
            values = Counter(trips=1, orders=len(trip.orders), reward_yen=c.reward)
            paid_records[trip.courier.id].update(values)
            monthly_records[trip.courier.id].update(values)
            if trip.finish <= cutoff:
                inbound = trip.store_at - trip.assigned
                bound = trip.finish - trip.assigned
                sites = sorted({o.destination for o in trip.orders})
                route = sites[0] if len(sites) == 1 else "multi"
                burden[(route, len(trip.orders))].append((
                    bound, inbound, trip.depart - trip.store_at, trip.finish - trip.depart,
                    c.reward * 60 / bound if bound else 0,
                    c.reward * 60 / (bound - inbound) if bound > inbound else 0,
                ))
        for slot, agg in enumerate(slots):
            agg.add(slice_day(minute_orders[slot], slot_trips[slot], active_trips[slot],
                              slot * 30, (slot + 1) * 30, day.availability[slot], settings, c))
        for campus, agg in campuses.items():
            selected = campus_trips[campus]
            agg.add(slice_day(campus_orders[campus], selected, selected, 0, cutoff, 0, settings, c))
        lunch_start, lunch_end = settings.service["lunch_start"], settings.service["lunch_end"]
        lunch_slots = range(lunch_start // 30, lunch_end // 30)
        lunch_concurrent = max(slots[slot].days[-1]["peak_couriers"] for slot in lunch_slots)
        lunch_trips = sum(len(slot_trips[slot]) for slot in lunch_slots)
        lunch_unique = len({t.courier.id for slot in lunch_slots for t in active_trips[slot]})
        lunch_people.append((lunch_concurrent, lunch_trips, lunch_unique))
        month_completed += counts["completed"]
        daily.append({
            "condition": c.name, "seed": seed, "sales_date": date,
            **{key: counts[key] for key in ("requests", "accepted", "rejected", "completed", "within_target",
                                            "within_deadline", "assigned_trips", "paid_trips", "unique_couriers",
                                            "peak_couriers", "unmatched_supply", "cooked_unmatched")},
            "lunch_peak_couriers": lunch_concurrent, "lunch_assigned_trips": lunch_trips,
            "lunch_unique_couriers": lunch_unique, "ordinary_orders": len(day.ordinary_waits),
            "ordinary_wait_minutes": mean(day.ordinary_waits) if day.ordinary_waits else None,
            "control_orders": len(day.control_waits),
            "control_wait_minutes": mean(day.control_waits) if day.control_waits else None,
            "ordinary_increase_minutes": pair_wait, **participant_metrics(paid_records, "daily"),
        })
        if (index + 1) % month_days == 0:
            month_number = (index + 1) // month_days
            trips = sum(r["trips"] for r in monthly_records.values())
            common = {"condition": c.name, "month": month_number}
            for price, maintenance in product((0, *settings.product_values), (settings.maintenance,)):
                monthly.append({**common, **month_finance(
                    settings, c, month_completed, trips, len(monthly_records), price, maintenance
                )})
            if settings.maintenance != 0:
                monthly.append({**common, **month_finance(settings, c, month_completed, trips, len(monthly_records), 0, 0)})
            employee.append({**common, **participant_metrics(monthly_records, "monthly")})
            month_completed = 0
            monthly_records.clear()
    summary = {"condition": c.name, "days": trials, **overall.summary(), **columns("ordinary_increase_minutes", interval(waits))}
    for key, values in zip(("peak_couriers", "assigned_trips", "unique_couriers"), zip(*lunch_people)):
        summary.update(columns(f"lunch_mean_{key}", interval(values)))
        summary[f"lunch_p95_{key}"] = percentile(values, .95)
    summary["ordinary_wait_minutes"] = mean(r["ordinary_wait_minutes"] for r in daily if r["ordinary_wait_minutes"] is not None) if c.ordinary_lunch else None
    summary["control_wait_minutes"] = mean(r["control_wait_minutes"] for r in daily if r["control_wait_minutes"] is not None) if c.ordinary_lunch else None
    main_months = [r for r in monthly if r["product_yen"] == 0 and r["maintenance_yen"] == settings.maintenance]
    critical = 2.145 if len(main_months) == 15 else 2.0
    summary.update(columns("monthly_balance_yen", interval([r["monthly_balance_yen"] for r in main_months], critical=critical)))
    for key in ("monthly_fee_income_yen", "monthly_rewards_yen", "monthly_payment_cost_yen", "monthly_fixed_yen",
                "monthly_completed", "monthly_paid_trips", "monthly_payees", "cost_per_completed_yen",
                "break_even_monthly_completed", "required_fee_yen", "subsidy_yen"):
        values = [r[key] for r in main_months if r[key] is not None]
        summary[key] = mean(values) if values else None
    summary["loss_month_rate"] = mean(r["monthly_balance_yen"] < 0 for r in main_months)
    thresholds = settings.criteria
    for key, metric in (("completion", "rate_completed"), ("target", "rate_within_target"), ("deadline", "rate_within_deadline")):
        summary[f"pass_{key}"] = summary[metric] is not None and summary[metric] >= thresholds[key]
    summary["pass_ordinary"] = summary["ordinary_increase_minutes"] <= thresholds["ordinary_increase"]
    summary["pass_balance"] = summary["monthly_balance_yen"] >= thresholds["monthly_balance"]
    summary["all_conditions_met"] = all(summary[f"pass_{key}"] for key in ("completion", "target", "deadline", "ordinary", "balance"))
    params = asdict(c)
    del params["name"]
    params["destinations"] = ",".join(c.destinations)
    params["registered"] = c.registered if c.registered is not None else "unlimited"
    return {
        "summary": [{**summary, **params}],
        "30min": [{"condition": c.name, "start": clock(settings.service, i * 30),
                   "end": clock(settings.service, (i + 1) * 30), **agg.summary()} for i, agg in enumerate(slots)],
        "campus": [{"condition": c.name, "campus": d, **agg.summary()} for d, agg in campuses.items()],
        "daily": daily,
        "monthly": monthly,
        "participants-monthly": employee,
        "duration-histogram": [{"condition": c.name, "campus": d, "minutes_floor": m, "count": n}
                               for d, bins in histogram.items() for m, n in sorted(bins.items())],
        "courier-burden": [
            {"condition": c.name, "route": route, "orders_in_trip": size, "trips": len(rows),
             **dict(zip(("bound_minutes", "to_store_minutes", "pickup_wait_minutes", "delivery_minutes",
                         "yen_hour_with_inbound", "yen_hour_without_inbound"), map(mean, zip(*rows))))}
            for (route, size), rows in sorted(burden.items())
        ],
    }


def postprocess(results, settings):
    index = {row["condition"]: row for row in results["summary"]}
    standard, single = index["standard"], index["batch-size-1"]
    for row in results["summary"]:
        reference = (single if row["condition"] == "standard" or row["condition"].startswith(("batch-size-", "batch-wait-", "extra-"))
                     else None)
        if row["condition"].startswith("short-econ-") and not row["condition"].endswith("-direct"):
            reference = index[row["condition"] + "-direct"]
        if row["condition"] == "unlimited":
            reference = index["unlimited-direct"]
        row["trips_saved_per_day"] = reference["mean_paid_trips"] - row["mean_paid_trips"] if reference else None
        row["monthly_rewards_saved_yen"] = row["trips_saved_per_day"] * row["reward"] * settings.finance.business_days if reference else None
        row["mean_order_minutes_added"] = delta(row, reference, "mean_minutes")
        row["mean_courier_minutes_added"] = delta(row, reference, "mean_bound")


def finance_summary(results):
    groups = defaultdict(list)
    for row in results["monthly"]:
        groups[(row["condition"], row["product_yen"], row["maintenance_yen"])].append(row)
    for (condition, price, maintenance), rows in groups.items():
        yield {
            "condition": condition, "product_yen": price, "maintenance_yen": maintenance,
            "months": len(rows), "loss_month_rate": mean(r["monthly_balance_yen"] < 0 for r in rows),
            **columns("monthly_balance_yen", interval(
                [r["monthly_balance_yen"] for r in rows], critical=2.145 if len(rows) == 15 else 2.0
            )),
            **{key: mean(values) if (values := [r[key] for r in rows if r[key] is not None]) else None
               for key in rows[0] if key not in {"condition", "month", "product_yen", "maintenance_yen", "monthly_balance_yen"}},
        }


def delta(row, reference, key):
    if reference is not None and row[key] is not None and reference[key] is not None:
        return row[key] - reference[key]
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("scenarios/volunteer-courier.toml"))
    parser.add_argument("--output-dir", type=Path, help="保存先。省略時は日付・連番のフォルダ")
    parser.add_argument("--trials", type=int, default=300)
    parser.add_argument("--seed", type=int, default=42000)
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    settings = load_settings(args.config)
    if args.trials < settings.finance.business_days or args.trials % settings.finance.business_days:
        parser.error("--trials must be a positive multiple of the month length")
    jobs = [(settings, c, args.seed, args.trials) for c in conditions(settings)]
    results = defaultdict(list)

    def collect(outputs):
        for i, output in enumerate(outputs, 1):
            for table, rows in output.items():
                results[table].extend(rows)
            if i % 20 == 0 or i == len(jobs):
                print(f"{i}/{len(jobs)} conditions", flush=True)

    if args.workers > 1:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            collect(pool.map(evaluate, jobs))
    else:
        collect(map(evaluate, jobs))
    postprocess(results, settings)
    results["finance-summary"] = list(finance_summary(results))
    output = args.output_dir or create_run_dir()
    tables = output / "tables"
    tables.mkdir(parents=True, exist_ok=True)
    for name, rows in results.items():
        if rows:
            write_csv(tables / f"{name}.csv", rows)
    demand = []
    for column, date in enumerate(settings.demand["dates"]):
        regular = weights(settings, column)
        alternative = weights(settings, column, delivery=True, alternative=True)
        for slot, (r, a) in enumerate(zip(regular, alternative)):
            demand.append({"date": date, "start": clock(settings.service, slot * 30),
                           "sales_level": settings.demand["sales_levels"][slot][column], "ordinary_weight": r,
                           "delivery_alternative_weight": a})
    write_csv(tables / "sales-weights.csv", demand)
    write_csv(tables / "run.csv", [{"seed": args.seed, "days": args.trials, "conditions": len(jobs),
                                            "business_days_per_month": settings.finance.business_days,
                                            **{f"walk_store_{campus}": minutes
                                               for campus, minutes in settings.routes["store"].items()},
                                            "pickup_minutes": settings.service["pickup"],
                                            "handoff_minutes": settings.service["handoff"]}])
    print(f"保存先 {output}")


if __name__ == "__main__":
    main()
