"""観測終了時点の配達時間・未配達・配達者種別の集計。"""

from dataclasses import dataclass
from statistics import fmean, median, quantiles

from ..simulation.engine import SimulationResult


@dataclass(frozen=True)
class DeliveryMetrics:
    delivery_orders: int
    visitor_orders: int
    completed_deliveries: int
    undelivered_rate: float | None
    waiting_for_courier_at_end: int
    completed_by_visitors: int
    completed_by_passersby: int
    mean_delivery_minutes: float | None
    median_delivery_minutes: float | None
    p90_delivery_minutes: float | None


def summarize(result: SimulationResult) -> DeliveryMetrics:
    times = []
    visitors = 0
    passersby = 0
    waiting = 0
    for state in result.orders:
        plan = state.delivery
        if plan is None:
            waiting += state.ready_at <= result.end_minute
        elif plan.delivered_at <= result.end_minute:
            times.append(plan.delivered_at - state.request.at)
            if plan.courier_kind == "visitor":
                visitors += 1
            else:
                passersby += 1

    total = len(result.orders)
    completed = len(times)
    if completed > 1:
        p90 = quantiles(times, n=10, method="inclusive")[8]
    else:
        p90 = times[0] if times else None

    return DeliveryMetrics(
        delivery_orders=total,
        visitor_orders=result.visitor_orders,
        completed_deliveries=completed,
        undelivered_rate=(total - completed) / total if total else None,
        waiting_for_courier_at_end=waiting,
        completed_by_visitors=visitors,
        completed_by_passersby=passersby,
        mean_delivery_minutes=fmean(times) if times else None,
        median_delivery_minutes=median(times) if times else None,
        p90_delivery_minutes=p90,
    )
