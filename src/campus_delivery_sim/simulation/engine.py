"""来店、通過、注文、調理完了を時刻順に処理する。"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import IntEnum
from functools import partial
from heapq import heappop, heappush
from itertools import count
from random import Random
from typing import Literal

from ..config import AreaMatchingConfig, SimulationConfig
from ..models.courier import Courier, Trip
from ..models.order import DeliveryOrder, DeliveryRequest
from ..models.store import Kitchen
from .arrivals import SimulationInputs, create_courier
from .matching import DeliveryPlan, can_deliver_to_area, find_eligible_courier, plan_delivery

ScenarioMode = Literal["baseline", "with-passersby"]


class EventPriority(IntEnum):
    DELIVERY_READY = 0
    TRIP_ARRIVAL = 1
    DELIVERY_REQUEST = 2
    VISITOR_LEAVES = 3


class OfferOutcome(IntEnum):
    """通行時に一番先まで進んだ判定を残すための順序。"""

    NO_WAITING_ORDER = 0
    AREA_MISMATCH = 1
    DETOUR_TOO_LONG = 2
    DECLINED = 3
    ACCEPTED = 4


@dataclass(frozen=True)
class OfferDecision:
    outcome: OfferOutcome
    order_id: str | None = None
    additional_minutes: float | None = None


@dataclass
class SimulatedOrder:
    request: DeliveryRequest
    order: DeliveryOrder
    ready_at: float
    delivery: DeliveryPlan | None = None
    assigned_at: float | None = None


@dataclass(frozen=True)
class SimulationResult:
    orders: tuple[SimulatedOrder, ...]
    end_minute: float
    visitor_orders: int
    passerby_decisions: dict[str, OfferDecision] = field(default_factory=dict)
    visitor_ready_times: dict[str, float] = field(default_factory=dict)


@dataclass
class PresentCourier:
    trip: Trip
    courier: Courier
    own_ready_at: float | None


def _assign_order(order: DeliveryOrder, courier: Courier) -> None:
    order.assigned_courier_id = courier.id
    courier.assigned_order_id = order.id


def handle_delivery_order_arrival(
    order: DeliveryOrder,
    couriers_at_store: Iterable[Courier],
    config: AreaMatchingConfig,
) -> Courier | None:
    """注文が入った時点で割り当て、新たに引き受けた配達者を返す。"""
    if order.assigned_courier_id is not None:
        return None

    courier = find_eligible_courier(order, couriers_at_store, config)
    if courier is not None:
        _assign_order(order, courier)
    return courier


def simulate(
    config: SimulationConfig, inputs: SimulationInputs, mode: ScenarioMode, seed: int = 0
) -> SimulationResult:
    """共通の需要と移動の記録から、指定したシナリオを独立して実行する。"""
    if mode not in ("baseline", "with-passersby"):
        raise ValueError(f"未知のシナリオです: {mode}")
    return _Simulation(config, mode, seed).run(inputs)


class _Simulation:
    def __init__(self, config: SimulationConfig, mode: ScenarioMode, seed: int) -> None:
        self.config = config
        self.mode = mode
        self.kitchen = Kitchen(config.cooking_orders_per_hour)
        self.events: list[tuple[float, EventPriority, int, Callable[[], object]]] = []
        self.event_sequence = count()
        self.visitors: dict[str, PresentCourier] = {}
        self.orders: list[SimulatedOrder] = []
        self.waiting: dict[str, SimulatedOrder] = {}
        self.visitor_orders = 0
        self.passerby_decisions: dict[str, OfferDecision] = {}
        self.visitor_ready_times: dict[str, float] = {}
        self.area_rng = {kind: Random(f"{seed}:area:{kind}") for kind in ("visitor", "passerby")}
        self.participation_rng = Random(f"{seed}:baseline-participation")
        self.acceptance_rng = Random(f"{seed}:acceptance")

    def run(self, inputs: SimulationInputs) -> SimulationResult:
        self._schedule_inputs(inputs)
        while self.events and self.events[0][0] <= self.config.end_minute:
            _, _, _, handle = heappop(self.events)
            handle()
        return SimulationResult(
            tuple(self.orders), self.config.end_minute, self.visitor_orders,
            self.passerby_decisions, self.visitor_ready_times,
        )

    def _schedule_inputs(self, inputs: SimulationInputs) -> None:
        trip_ids = set()
        for trip in inputs.trips:
            if trip.id in trip_ids:
                raise ValueError(f"移動IDが重複しています: {trip.id}")
            trip_ids.add(trip.id)
            self._validate_arrival(trip.at, trip.destination)
            if trip.current_location not in self.config.campus.areas:
                raise ValueError(f"現在地が登録されていません: {trip.current_location}")
            if trip.kind == "visitor" and trip.current_location != self.config.store_location:
                raise ValueError("来店者の現在地は店舗にしてください")
            if trip.kind not in ("visitor", "passerby"):
                raise ValueError(f"未知の移動種別です: {trip.kind}")
            if self.mode == "with-passersby" or trip.kind == "visitor":
                self._schedule(trip.at, EventPriority.TRIP_ARRIVAL, partial(self._trip_arrived, trip))

        order_ids = set()
        for request in inputs.orders:
            if request.id in order_ids:
                raise ValueError(f"配達注文IDが重複しています: {request.id}")
            order_ids.add(request.id)
            self._validate_arrival(request.at, request.destination)
            self._schedule(request.at, EventPriority.DELIVERY_REQUEST, partial(self._order_arrived, request))

    def _validate_arrival(self, at: float, destination: str) -> None:
        if not 0 <= at <= self.config.end_minute:
            raise ValueError(f"発生時刻が観測期間外です: {at}")
        if destination not in self.config.campus.areas:
            raise ValueError(f"行き先が登録されていません: {destination}")

    def _schedule(self, at: float, priority: EventPriority, handle: Callable[[], object]) -> None:
        heappush(self.events, (at, priority, next(self.event_sequence), handle))

    def _trip_arrived(self, trip: Trip) -> None:
        own_ready_at = None
        if trip.kind == "visitor":
            self.visitor_orders += 1
            own_ready_at = self.kitchen.enqueue(trip.at)
            self.visitor_ready_times[trip.id] = own_ready_at

        if self.mode == "baseline":
            if self.participation_rng.random() >= self.config.baseline_participation_probability:
                return

        home_area_id = trip.home_area_id
        if home_area_id is None:
            home_area_id = self.config.campus.areas[trip.destination]
        courier = create_courier(
            trip.id, home_area_id, self.config.area_matching, self.area_rng[trip.kind]
        )
        present = PresentCourier(trip, courier, own_ready_at)
        if own_ready_at is not None:
            self.visitors[trip.id] = present
            self._schedule(own_ready_at, EventPriority.VISITOR_LEAVES, partial(self.visitors.pop, trip.id, None))

        if self.mode == "with-passersby":
            furthest = OfferDecision(OfferOutcome.NO_WAITING_ORDER)
            for order in self.waiting.values():
                decision = self._offer(order, present, trip.at)
                if decision.outcome > furthest.outcome:
                    furthest = decision
                if decision.outcome == OfferOutcome.ACCEPTED:
                    break
            if trip.kind == "passerby":
                self.passerby_decisions[trip.id] = furthest

    def _order_arrived(self, request: DeliveryRequest) -> None:
        order = DeliveryOrder(request.id, self.config.campus.areas[request.destination])
        state = SimulatedOrder(request, order, self.kitchen.enqueue(request.at))
        self.orders.append(state)
        if self.mode == "baseline":
            self._assign_baseline(state)
        else:
            self._schedule(state.ready_at, EventPriority.DELIVERY_READY, partial(self._delivery_ready, state))

    def _assign_baseline(self, state: SimulatedOrder) -> None:
        courier = handle_delivery_order_arrival(
            state.order, (visitor.courier for visitor in self.visitors.values()), self.config.area_matching
        )
        if courier is None:
            return

        visitor = self.visitors.pop(courier.id)
        assert visitor.own_ready_at is not None
        leave_at = max(visitor.own_ready_at, state.ready_at)
        delivered_at = leave_at + self.config.baseline_delivery_minutes
        onward = self.config.campus.walk(state.request.destination, visitor.trip.destination)
        state.assigned_at = state.request.at
        state.delivery = DeliveryPlan(courier.id, "visitor", leave_at, delivered_at, delivered_at + onward)

    def _delivery_ready(self, state: SimulatedOrder) -> None:
        self.waiting[state.order.id] = state
        for visitor in self.visitors.values():
            if self._offer(state, visitor, state.ready_at).outcome == OfferOutcome.ACCEPTED:
                return

    def _offer(self, state: SimulatedOrder, candidate: PresentCourier, at: float) -> OfferDecision:
        order_id = state.order.id
        if not can_deliver_to_area(state.order, candidate.courier, self.config.area_matching):
            return OfferDecision(OfferOutcome.AREA_MISMATCH, order_id)
        plan = plan_delivery(
            candidate.trip, state.request.destination, at, state.ready_at, candidate.own_ready_at, self.config
        )
        assert plan.additional_minutes is not None
        if plan.additional_minutes > self.config.extra_time_limit_minutes:
            return OfferDecision(OfferOutcome.DETOUR_TOO_LONG, order_id, plan.additional_minutes)
        if self.acceptance_rng.random() >= self.config.acceptance_probability:
            return OfferDecision(OfferOutcome.DECLINED, order_id, plan.additional_minutes)

        _assign_order(state.order, candidate.courier)
        state.assigned_at = at
        state.delivery = plan
        self.waiting.pop(order_id)
        self.visitors.pop(candidate.trip.id, None)
        return OfferDecision(OfferOutcome.ACCEPTED, order_id, plan.additional_minutes)
