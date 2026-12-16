"""エリア条件と、ついで配達の経路・追加時間の計算。"""

from collections.abc import Iterable
from dataclasses import dataclass

from ..config import AreaMatchingConfig, SimulationConfig
from ..models.courier import Courier, Trip, TripKind
from ..models.order import DeliveryOrder


@dataclass(frozen=True)
class DeliveryPlan:
    courier_id: str
    courier_kind: TripKind
    leave_store_at: float
    delivered_at: float
    original_destination_arrival_at: float
    additional_minutes: float | None = None


def can_deliver_to_area(order: DeliveryOrder, courier: Courier, config: AreaMatchingConfig) -> bool:
    return (
        not config.enforce_area_match
        or courier.can_cross_areas
        or (order.destination_area_id is not None and order.destination_area_id == courier.home_area_id)
    )


def find_eligible_courier(
    order: DeliveryOrder,
    couriers_at_store: Iterable[Courier],
    config: AreaMatchingConfig,
) -> Courier | None:
    """店舗にいる未割当の配達参加者から、条件を満たす最初の人を返す。"""
    for courier in couriers_at_store:
        if courier.assigned_order_id is None and can_deliver_to_area(order, courier, config):
            return courier
    return None


def plan_delivery(
    trip: Trip,
    delivery_destination: str,
    offer_at: float,
    delivery_ready_at: float,
    own_ready_at: float | None,
    config: SimulationConfig,
) -> DeliveryPlan:
    """本人注文の待ち時間を差し引いた追加時間と、配達後までの行程を求める。"""
    walk = config.campus.walk
    store = config.store_location
    direct = walk(trip.current_location, trip.destination)
    to_store = walk(trip.current_location, store)
    to_delivery = walk(store, delivery_destination)
    onward = walk(delivery_destination, trip.destination)

    departure_without_delivery = offer_at if own_ready_at is None else max(offer_at, own_ready_at)
    reach_store_after_own_order = departure_without_delivery + to_store
    pickup_at = max(reach_store_after_own_order, delivery_ready_at)
    extra_wait = pickup_at - reach_store_after_own_order
    added_walking = max(0.0, to_store + to_delivery + onward - direct)
    leave_store_at = pickup_at + config.pickup_minutes
    delivered_at = leave_store_at + to_delivery + config.dropoff_minutes

    return DeliveryPlan(
        courier_id=trip.id,
        courier_kind=trip.kind,
        leave_store_at=leave_store_at,
        delivered_at=delivered_at,
        original_destination_arrival_at=delivered_at + onward,
        additional_minutes=added_walking + extra_wait + config.pickup_minutes + config.dropoff_minutes,
    )
