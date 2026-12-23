"""Metric aggregation with demand denominators and day-clustered uncertainty."""

from collections import Counter
from dataclasses import dataclass, field
from math import ceil, sqrt
from statistics import mean, stdev


TIME_PARTS = ("match", "cook", "pickup", "batch", "walk", "handoff")


def percentile(values, p):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(ceil(p * len(ordered)) - 1, 0)]


def interval(values, *, critical=1.96):
    if not values:
        return None, None, None
    center = mean(values)
    margin = critical * stdev(values) / sqrt(len(values)) if len(values) > 1 else 0
    return center, center - margin, center + margin


def ratio_interval(numerators, denominators):
    total = sum(denominators)
    if total == 0:
        return None, None, None
    value = sum(numerators) / total
    if value in (0, 1):
        # With no successes or no failures, residual variance is zero. Use a
        # conservative Wilson endpoint with one observation per nonempty day.
        n_days = sum(n > 0 for n in denominators)
        edge = 1.96 ** 2 / (n_days + 1.96 ** 2)
        return (0, 0, edge) if value == 0 else (1, 1 - edge, 1)
    residuals = [yes - n * value for yes, n in zip(numerators, denominators)]
    margin = 1.96 * stdev(residuals) * sqrt(len(residuals)) / total if len(residuals) > 1 else 0
    return value, max(0, value - margin), min(1, value + margin)


def peak(trips, start, end, cutoff):
    events = []
    for trip in trips:
        stop = min(trip.finish if trip.handoffs else cutoff, cutoff)
        a, b = max(start, trip.assigned), min(end, stop)
        if a < b:
            events.extend(((a, 1), (b, -1)))
    current = maximum = 0
    for _, delta in sorted(events):
        current += delta
        maximum = max(maximum, current)
    return maximum


def paid(trip, cutoff):
    return trip.depart is not None and trip.depart <= cutoff


def order_counts(orders, service):
    cutoff, limit = service["observe_until"], service["deadline"]
    counts = Counter()
    durations = []
    for order in orders:
        counts["requests"] += 1
        if not order.accepted:
            counts["rejected"] += 1
            continue
        counts["accepted"] += 1
        if order.matched is None:
            counts["unmatched_supply"] += 1
            counts["cooked_unmatched"] += order.ready is not None and order.ready <= cutoff
        else:
            counts["matched"] += 1
        duration = order.handoff - order.at if order.handoff is not None else None
        late = (duration is not None and duration > limit) or (duration is None and order.at + limit <= cutoff)
        counts["late_accepted"] += late
        if late:
            # Counterfactual flags may overlap. Record blocked/as-yet-unobserved orders as late too.
            counts["late_cooking"] += (
                (order.ready is not None and order.ready > order.at + limit)
                or (duration is not None and 0 < order.components["cook"] and duration - order.components["cook"] <= limit)
            )
            counts["late_walking"] += (duration is not None and 0 < order.components["walk"]
                                       and duration - order.components["walk"] <= limit)
        if duration is None:
            counts["unfinished_accepted"] += 1
            continue
        durations.append(duration)
        counts["completed"] += 1
        counts["within15"] += duration <= 15
        counts["within_target"] += duration <= service["target"]
        counts["within_deadline"] += duration <= limit
        for part, value in order.components.items():
            counts[f"minutes_{part}"] += value
    return counts, durations


COUNTS = (
    "requests", "accepted", "rejected", "matched", "completed", "within15", "within_target", "within_deadline",
    "late_accepted", "late_cooking", "late_walking", "unfinished_accepted", "unmatched_supply", "cooked_unmatched",
    "assigned_trips", "paid_trips", "unique_couriers", "peak_couriers", "available_roster",
    "grouped_trips", "orders_in_paid_trips", "rejoin_eligible", "rejoined",
)

TRIP_MEANS = ("bound", "to_store", "pickup_wait", "delivery", "yen_hour_with_inbound", "yen_hour_without_inbound")


def slice_day(orders, trips, intersecting, start, end, available, settings, condition):
    cutoff = settings.service["observe_until"]
    row, durations = order_counts(orders, settings.service)
    row["assigned_trips"] = len(trips)
    row["unique_couriers"] = len({t.courier.id for t in intersecting})
    row["peak_couriers"] = peak(intersecting, start, end, cutoff)
    row["available_roster"] = available
    for trip in trips:
        if not paid(trip, cutoff):
            continue
        row["paid_trips"] += 1
        row["grouped_trips"] += len(trip.orders) > 1
        row["orders_in_paid_trips"] += len(trip.orders)
        if trip.finish > cutoff:
            continue
        inbound = trip.store_at - trip.assigned
        bound = trip.finish - trip.assigned
        row["finished_trips"] += 1
        row["bound"] += bound
        row["to_store"] += inbound
        row["pickup_wait"] += trip.depart - trip.store_at
        row["delivery"] += trip.finish - trip.depart
        row["yen_hour_with_inbound"] += condition.reward * 60 / bound if bound else 0
        row["yen_hour_without_inbound"] += condition.reward * 60 / (bound - inbound) if bound > inbound else 0
        row["rejoin_eligible"] += trip.courier.id.startswith("C") and trip.rejoin_eligible
        row["rejoined"] += trip.rejoined
    return row, durations


def columns(label, values):
    return dict(zip((label, f"{label}_ci_low", f"{label}_ci_high"), values))


@dataclass
class Aggregate:
    days: list[Counter] = field(default_factory=list)
    durations: list[float] = field(default_factory=list)

    def add(self, measurement):
        counts, durations = measurement
        self.days.append(counts)
        self.durations.extend(durations)

    def summary(self):
        totals = sum(self.days, Counter())
        result = {}
        for metric in COUNTS:
            result.update(columns(f"mean_{metric}", interval([day[metric] for day in self.days])))
        for metric in ("assigned_trips", "unique_couriers", "peak_couriers", "available_roster"):
            result[f"p95_{metric}"] = percentile([day[metric] for day in self.days], 0.95)
        for metric in ("completed", "within15", "within_target", "within_deadline"):
            result.update(columns(f"rate_{metric}", ratio_interval(
                [day[metric] for day in self.days], [day["requests"] for day in self.days]
            )))
        result["mean_minutes"] = mean(self.durations) if self.durations else None
        for p in (50, 90, 95):
            result[f"p{p}_minutes"] = percentile(self.durations, p / 100)
        for part in TIME_PARTS:
            result[f"mean_minutes_{part}"] = totals[f"minutes_{part}"] / totals["completed"] if totals["completed"] else None
        for metric in TRIP_MEANS:
            result[f"mean_{metric}"] = totals[metric] / totals["finished_trips"] if totals["finished_trips"] else None
        for key, numerator, denominator in (
            ("orders_per_trip", "orders_in_paid_trips", "paid_trips"),
            ("batch_rate", "grouped_trips", "paid_trips"),
            ("rejoin_rate", "rejoined", "rejoin_eligible"),
        ):
            result[key] = totals[numerator] / totals[denominator] if totals[denominator] else None
        return result
