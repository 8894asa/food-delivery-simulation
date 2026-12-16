"""配達需要と学内移動の独立した発生処理。"""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from random import Random

from ..config import AreaMatchingConfig, SimulationConfig, TrafficPeriod
from ..models.courier import Courier, Trip
from ..models.order import DeliveryRequest


@dataclass(frozen=True)
class SimulationInputs:
    orders: tuple[DeliveryRequest, ...] = ()
    trips: tuple[Trip, ...] = ()


def create_courier(
    courier_id: str,
    home_area_id: str | None,
    config: AreaMatchingConfig,
    rng: Random,
) -> Courier:
    """配達参加時に、エリアを越えられるかどうかを一度だけ抽選する。"""
    return Courier(
        id=courier_id,
        home_area_id=home_area_id,
        can_cross_areas=rng.random() < config.cross_area_courier_rate,
    )


def _arrivals(
    period: TrafficPeriod, hourly_rate: float, destinations: dict[str, float], rng: Random
) -> Iterator[tuple[float, str]]:
    if hourly_rate == 0:
        return

    locations = tuple(destinations)
    weights = tuple(destinations.values())
    at = period.start_minute + 60 * rng.expovariate(hourly_rate)
    while at < period.end_minute:
        yield at, rng.choices(locations, weights=weights)[0]
        at += 60 * rng.expovariate(hourly_rate)


def generate_inputs(config: SimulationConfig, seed: int) -> SimulationInputs:
    """時間帯ごとに注文、来店者、通行人を別々のポアソン過程から生成する。"""
    order_rng = Random(f"{seed}:orders")
    visitor_rng = Random(f"{seed}:visitors")
    passerby_rng = Random(f"{seed}:passersby")
    orders = []
    visitors = []
    passersby = []
    periods = config.periods
    if periods and periods[-1].end_minute < config.end_minute:
        last_period = periods[-1]
        periods += (replace(
            last_period,
            start_minute=last_period.end_minute,
            end_minute=config.end_minute,
            delivery_orders_per_hour=0,
            visitors_per_hour=0,
        ),)
    for period in periods:
        for at, destination in _arrivals(
            period, period.delivery_orders_per_hour, period.delivery_destinations, order_rng
        ):
            orders.append(DeliveryRequest(f"order-{len(orders) + 1}", at, destination))
        for at, destination in _arrivals(
            period, period.visitors_per_hour, period.visitor_destinations, visitor_rng
        ):
            visitors.append(Trip(f"visitor-{len(visitors) + 1}", at, "visitor", config.store_location, destination))
        for at, destination in _arrivals(
            period, period.passersby_per_hour, period.passerby_destinations, passerby_rng
        ):
            passersby.append(Trip(f"passerby-{len(passersby) + 1}", at, "passerby", config.passage_location, destination))

    return SimulationInputs(tuple(orders), tuple(visitors + passersby))
