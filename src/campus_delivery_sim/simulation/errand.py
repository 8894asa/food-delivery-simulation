"""利用希望が発生した場で引受を決め、成立した依頼だけを注文する。"""

from collections import Counter
from collections.abc import Callable
from copy import copy
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from functools import partial
from heapq import heappop, heappush
from itertools import count
from random import Random

from ..config import SimulationConfig
from ..errand_config import DayProfile, ErrandConfig
from ..models.courier import Courier, Trip, TripKind
from ..models.order import DeliveryOrder, DeliveryRequest
from ..models.store import Kitchen
from .arrivals import SimulationInputs, create_courier
from .matching import DeliveryPlan, can_deliver_to_area, plan_delivery


class MissReason(StrEnum):
    NO_CANDIDATE = "no_candidate"
    TIME_MISMATCH = "time_mismatch"
    ROUTE_MISMATCH = "route_mismatch"
    ALL_DECLINED = "all_declined"


class EventPriority(IntEnum):
    ARRIVAL = 0
    REQUEST = 1
    PURCHASE = 2


@dataclass
class ErrandOrder:
    request: DeliveryRequest
    deadline_at: float
    miss_reason: MissReason | None = MissReason.NO_CANDIDATE
    courier: Trip | None = None
    predicted_additional_minutes: float | None = None
    purchased_at: float | None = None
    ready_at: float | None = None
    delivery: DeliveryPlan | None = None

    def status_at(self, end: float) -> str:
        if self.courier is None:
            return "missed"
        if self.delivery is None or self.delivery.delivered_at > end:
            return "unfinished"
        return "on_time" if self.delivery.delivered_at <= self.deadline_at else "late"

    def actual_additional_minutes(self, end: float) -> float | None:
        if self.delivery is not None and self.delivery.original_destination_arrival_at <= end:
            return self.delivery.additional_minutes
        return None


@dataclass
class PresentTrip:
    trip: Trip
    contact_until: float
    courier: Courier | None
    available: bool
    purchase_at: float
    own_ready_at: float | None = None
    errand: ErrandOrder | None = None


@dataclass(frozen=True)
class ErrandResult:
    orders: tuple[ErrandOrder, ...]
    end_minute: float
    visitor_waits: dict[str, float]
    participants: dict[TripKind, Counter]

    @property
    def errand_kitchen_orders(self) -> int:
        return sum(order.purchased_at is not None for order in self.orders)


def simulate_errands(
    config: SimulationConfig, settings: ErrandConfig, inputs: SimulationInputs, *,
    include_passersby: bool, reward_yen: int = 150, profile: DayProfile = DayProfile(), seed: int = 0,
) -> ErrandResult:
    return _Simulation(config, settings, profile, reward_yen, seed).run(inputs, include_passersby)


class _Simulation:
    def __init__(
        self, config: SimulationConfig, settings: ErrandConfig, profile: DayProfile, reward: int, seed: int,
    ) -> None:
        self.config = config
        self.settings = settings
        self.profile = profile
        self.reward = reward
        self.seed = seed
        self.kitchen = Kitchen(config.cooking_orders_per_hour)
        self.events: list[tuple[float, EventPriority, int, Callable[[], None]]] = []
        self.sequence = count()
        self.present: dict[str, PresentTrip] = {}
        self.orders: list[ErrandOrder] = []
        self.visitor_waits: dict[str, float] = {}
        self.participants: dict[TripKind, Counter] = {"visitor": Counter(), "passerby": Counter()}

    def run(self, inputs: SimulationInputs, include_passersby: bool) -> ErrandResult:
        if len({trip.id for trip in inputs.trips}) != len(inputs.trips):
            raise ValueError("移動IDが重複しています")
        if len({request.id for request in inputs.orders}) != len(inputs.orders):
            raise ValueError("利用希望IDが重複しています")
        for trip in inputs.trips:
            self.validate_arrival(trip.at, trip.destination)
            if trip.kind not in self.participants or trip.current_location not in self.config.campus.areas:
                raise ValueError(f"移動の種別・現在地を確認してください: {trip.id}")
            if trip.kind == "visitor" and trip.current_location != self.config.store_location:
                raise ValueError("来店者の現在地は店舗にしてください")
            if trip.kind == "visitor" or include_passersby:
                self.schedule(trip.at, EventPriority.ARRIVAL, partial(self.arrive, trip))
            else:
                self.participants[trip.kind]["trips"] += 1
        for request in inputs.orders:
            self.validate_arrival(request.at, request.destination)
            self.schedule(request.at, EventPriority.REQUEST, partial(self.match, request))
        while self.events and self.events[0][0] <= self.config.end_minute:
            _, _, _, handle = heappop(self.events)
            handle()
        return ErrandResult(tuple(self.orders), self.config.end_minute, self.visitor_waits, self.participants)

    def validate_arrival(self, at: float, destination: str) -> None:
        if not 0 <= at <= self.config.end_minute or destination not in self.config.campus.areas:
            raise ValueError(f"発生時刻・行き先を確認してください: {at}, {destination}")

    def schedule(self, at: float, priority: EventPriority, handle: Callable[[], None]) -> None:
        heappush(self.events, (at, priority, next(self.sequence), handle))

    def arrive(self, trip: Trip) -> None:
        participant = getattr(self.settings, trip.kind)
        rng = Random(f"{self.seed}:errand:trip:{trip.id}")
        willing = rng.random() < participant.willingness * self.profile.willingness_multiplier
        available = rng.random() < participant.availability * self.profile.availability_multiplier
        participants = self.participants[trip.kind]
        participants["trips"] += 1
        participants["willing"] += willing
        participants["available_among_willing"] += willing and available
        courier = None
        if willing:
            area = trip.home_area_id
            if area is None:
                area = self.config.campus.areas[trip.destination]
            courier = create_courier(trip.id, area, self.config.area_matching, rng)
        if trip.kind == "visitor":
            purchase_at = trip.at + self.settings.visitor_order_minutes
            state = PresentTrip(trip, purchase_at, courier, available, purchase_at)
            self.schedule(purchase_at, EventPriority.PURCHASE, partial(self.purchase_visitor, state))
        else:
            state = PresentTrip(
                trip, trip.at + self.settings.passerby_contact_minutes, courier, available, trip.at
            )
        if willing:
            self.present[trip.id] = state

    def purchase_visitor(self, state: PresentTrip) -> None:
        state.own_ready_at = self.kitchen.enqueue(state.purchase_at)
        state.contact_until = state.own_ready_at + self.config.pickup_minutes
        self.visitor_waits[state.trip.id] = state.contact_until - state.trip.at
        if state.errand is not None:
            self.purchase_errand(state)

    def purchase_errand(self, state: PresentTrip) -> None:
        order = state.errand
        assert order is not None
        order.purchased_at = state.purchase_at
        order.ready_at = self.kitchen.enqueue(state.purchase_at)
        order.delivery = self.route(state.trip, order, order.ready_at, state.own_ready_at)

    def route(
        self, trip: Trip, order: ErrandOrder, ready: float, own_ready: float | None,
    ) -> DeliveryPlan:
        plan = plan_delivery(trip, order.request.destination, trip.at, ready, own_ready, self.config)
        if own_ready is None:
            # 通過時に直行した場合と比較するため、依頼まで通過地点にいた時間も含む。
            return plan
        # 共同受取と本人分だけの受取は同じ所要時間を仮定する。
        direct_arrival = own_ready + self.config.pickup_minutes + self.config.campus.walk(
            self.config.store_location, trip.destination
        )
        return DeliveryPlan(
            plan.courier_id, plan.courier_kind, plan.leave_store_at, plan.delivered_at,
            plan.original_destination_arrival_at,
            max(0.0, plan.original_destination_arrival_at - direct_arrival),
        )

    def match(self, request: DeliveryRequest) -> None:
        deadline = request.at + self.settings.deadline_after_request_minutes
        if self.settings.deadline_at_minute is not None:
            deadline = min(deadline, self.settings.deadline_at_minute)
        order = ErrandOrder(request, deadline)
        self.orders.append(order)
        for trip_id, state in tuple(self.present.items()):
            if state.contact_until < request.at:
                del self.present[trip_id]
                continue
            if self.offer(order, state):
                del self.present[trip_id]
                return

    def offer(self, order: ErrandOrder, state: PresentTrip) -> bool:
        trip = state.trip
        at = order.request.at
        participant = getattr(self.settings, trip.kind)
        if (
            not state.available or state.own_ready_at is not None or at < participant.available_from
            or (participant.available_until is not None and at >= participant.available_until)
        ):
            if order.miss_reason == MissReason.NO_CANDIDATE:
                order.miss_reason = MissReason.TIME_MISMATCH
            return False
        delivery_order = DeliveryOrder(order.request.id, self.config.campus.areas[order.request.destination])
        assert state.courier is not None
        if order.miss_reason != MissReason.ALL_DECLINED:
            order.miss_reason = MissReason.ROUTE_MISMATCH
        if not can_deliver_to_area(delivery_order, state.courier, self.config.area_matching):
            return False

        # 現時点で受注済みのキューから投影する。将来の来店・購入は投入しない。
        forecast = copy(self.kitchen)
        purchase_at = state.purchase_at
        own_ready = None
        if trip.kind == "visitor":
            own_ready = forecast.enqueue(purchase_at)
        else:
            purchase_at = at + self.config.campus.walk(trip.current_location, self.config.store_location)
            purchase_at += self.settings.passerby_order_minutes
        expected = self.route(trip, order, forecast.enqueue(purchase_at), own_ready).additional_minutes
        assert expected is not None
        if expected > self.settings.extra_time_limit_minutes:
            return False
        acceptance = self.settings.acceptance_at(self.reward, trip.kind, expected)
        draw = Random(f"{self.seed}:errand:offer:{order.request.id}:{trip.id}").random()
        if draw >= acceptance:
            order.miss_reason = MissReason.ALL_DECLINED
            return False

        order.miss_reason = None
        order.courier = trip
        order.predicted_additional_minutes = expected
        state.errand = order
        if trip.kind == "passerby":
            state.purchase_at = purchase_at
            self.schedule(purchase_at, EventPriority.PURCHASE, partial(self.purchase_errand, state))
        return True
