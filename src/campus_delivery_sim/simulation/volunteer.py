"""Event-driven walking delivery with registered, voluntarily participating couriers."""

from dataclasses import dataclass, field
from enum import Enum
from heapq import heappop, heappush
from itertools import count, permutations
from math import exp, log1p, sqrt
from random import Random

from ..models.order import DeliveryRequest
from ..volunteer_config import Condition, Settings


@dataclass
class KitchenQueue:
    """Whole-store rate; each of k stations processes at rate / k."""

    condition: Condition
    stations: list[float] = field(init=False)

    def __post_init__(self) -> None:
        self.stations = [0.0] * self.condition.parallel

    def ready(self, at: float, normal: float, *, commit: bool = True) -> float:
        variance = log1p(self.condition.duration_cv ** 2)
        multiplier = exp(sqrt(variance) * normal - variance / 2)
        station = min(range(len(self.stations)), key=self.stations.__getitem__)
        finish = max(at, self.stations[station]) + (
            60 * len(self.stations) / self.condition.orders_per_hour * multiplier
        )
        if commit:
            self.stations[station] = finish
        return finish


class CourierState(Enum):
    OFFLINE = "offline"
    AVAILABLE = "available"
    RESPONDING = "responding"
    TO_STORE = "to_store"
    PICKUP_WAIT = "pickup_wait"
    DELIVERING = "delivering"
    COMPLETE = "complete"


@dataclass
class Courier:
    id: str
    location: str
    near_minutes: float
    state: CourierState = CourierState.OFFLINE
    trips: int = 0
    returns: int = 0
    next_at: float = 0


@dataclass
class Order:
    request: DeliveryRequest
    cooking_draw: float
    accepted: bool = False
    offered: bool = False
    matched: float | None = None
    ready: float | None = None
    enqueued: float | None = None
    handoff: float | None = None
    components: dict[str, float] = field(default_factory=dict)
    tried: set[str] = field(default_factory=set)

    @property
    def at(self) -> float:
        return self.request.at

    @property
    def destination(self) -> str:
        return self.request.destination


@dataclass
class Trip:
    courier: Courier
    assigned: float
    store_at: float
    pickup_at: float
    anchor: Order
    orders: list[Order]
    handoffs: list[float] = field(default_factory=list)
    depart: float | None = None
    rejoined: bool = False
    rejoin_eligible: bool = False

    @property
    def finish(self) -> float:
        return self.handoffs[-1]


@dataclass
class Day:
    orders: list[Order]
    trips: list[Trip]
    ordinary_waits: list[float]
    control_waits: list[float]
    paired_control_waits: list[float]
    availability: list[int]


class VolunteerDay:
    def __init__(self, settings: Settings, condition: Condition, seed: int, day_index: int):
        self.cfg = settings
        self.c = condition
        self.seed = seed
        self.day_index = day_index
        self.end = settings.service["observe_until"]
        self.limit = settings.service["deadline"]
        self.pickup = settings.service["pickup"]
        self.drop = settings.service["handoff"]
        self.kitchen = KitchenQueue(condition)
        self.control = KitchenQueue(condition)
        self.events = []
        self.sequence = count()
        self.orders = []
        self.pending = {}
        self.holding = {}
        self.trips = []
        self.ordinary_waits = []
        self.control_waits = []
        self.paired_control_waits = []
        self.couriers = []
        self.rosters = []
        origins = settings.supply["origin_weights"]
        rng = Random(f"{seed}:initial-location")
        for i in range(condition.registered or 0):
            location = rng.choices(tuple(origins), tuple(origins.values()))[0]
            minutes = rng.uniform(*settings.supply["near_store_minutes"])
            self.couriers.append(Courier(f"C{i + 1:03}", location, minutes))
        for slot in range(settings.slots):
            rng = Random(f"{seed}:available:{slot}")
            chance = settings.supply["availability"][slot] * condition.availability_scale
            self.rosters.append([c for c in self.couriers if rng.random() < chance])

    def schedule(self, at, callback, *payload):
        heappush(self.events, (at, next(self.sequence), callback, payload))

    def cook(self, order, at):
        order.enqueued = at
        order.ready = self.kitchen.ready(at, order.cooking_draw)

    def walk(self, origin, destination):
        return self.cfg.walk(origin, destination, self.c)

    def inbound(self, courier):
        if courier.location == "near_store":
            return courier.near_minutes * self.c.inbound_scale
        return self.walk(courier.location, "store") * self.c.inbound_scale

    def candidates(self, at, order):
        roster = self.rosters[min(int(at / 30), len(self.rosters) - 1)]
        for courier in roster:
            if courier.next_at <= at and courier.trips < self.c.max_trips and courier.id not in order.tried:
                yield courier

    def update_availability(self, at, slot):
        roster = {c.id for c in self.rosters[slot]}
        for courier in self.couriers:
            if courier.state in (CourierState.OFFLINE, CourierState.AVAILABLE, CourierState.COMPLETE):
                self.make_available(at, courier, courier.id in roster)

    def make_available(self, at, courier, on_roster=None):
        if on_roster is None:
            slot = min(int(at / 30), len(self.rosters) - 1)
            on_roster = any(c is courier for c in self.rosters[slot])
        eligible = on_roster and courier.next_at <= at and courier.trips < self.c.max_trips
        courier.state = CourierState.AVAILABLE if eligible else CourierState.OFFLINE

    def can_admit(self, at, order):
        if self.c.admission == "none":
            return True
        ready = self.kitchen.ready(at, 0, commit=False)
        departure = ready
        if self.c.admission == "supply" and self.c.registered is not None:
            courier_walk = min((self.inbound(c) for c in self.candidates(at, order)), default=float("inf"))
            response = self.c.response_scale * sum(self.cfg.supply["response_minutes"]) / 2
            store_at = at + response + courier_walk
            if self.c.cook == "after":
                ready = self.kitchen.ready(at + response, 0, commit=False)
            departure = max(ready, store_at)
        finish = departure + self.pickup + self.walk("store", order.destination) + self.drop
        return finish <= min(at + self.limit, self.end)

    def receive(self, at, order):
        self.orders.append(order)
        if not self.can_admit(at, order):
            return
        order.accepted = True
        self.pending[order.request.id] = order
        if self.c.cook == "before":
            self.cook(order, at)
        self.attempt(at, order)

    def ordinary(self, at, normal, migrated):
        control_wait = self.control.ready(at, normal) - at
        self.control_waits.append(control_wait)
        if not migrated:
            self.paired_control_waits.append(control_wait)
            self.ordinary_waits.append(self.kitchen.ready(at, normal) - at)

    def attempt(self, at, order):
        if order.matched is not None or at > self.end or at > order.at + self.cfg.supply["max_offer_wait"]:
            return
        # Hold an eligible request for an existing run only until its already scheduled pickup.
        for trip in sorted(self.holding.values(), key=lambda t: t.anchor.destination != order.destination):
            if len(trip.orders) >= self.c.max_batch:
                continue
            if self.can_join(order, trip, at):
                self.join(at, order, trip)
                return
        if self.c.registered is None:
            courier = Courier(f"U{self.day_index:03}-{len(self.trips) + 1:03}", "store", 0)
            self.confirm(at, order, courier)
            return
        courier = min(self.candidates(at, order), key=self.inbound, default=None)
        if courier is None:
            self.retry(at, order)
            return
        order.offered = True
        courier.state = CourierState.RESPONDING
        courier.next_at = float("inf")
        rng = Random(f"{self.seed}:offer:{order.request.id}:{courier.id}")
        response = rng.uniform(*self.cfg.supply["response_minutes"]) * self.c.response_scale
        self.schedule(at + response, self.respond, order, courier, rng.random())

    def retry(self, at, order):
        self.schedule(at + self.cfg.supply["retry_minutes"], self.attempt, order)

    def respond(self, at, order, courier, draw):
        order.offered = False
        order.tried.add(courier.id)
        walk = self.walk("store", order.destination)
        expected = max(self.inbound(courier), (order.ready or self.kitchen.ready(at, 0, commit=False)) - at)
        expected += self.pickup + walk + self.drop
        supply = self.cfg.supply
        penalty = max(0, expected - supply["reference_minutes"]) * supply["accept_decay_per_minute"]
        probability = supply[f"accept{self.c.reward}"] * self.c.acceptance_scale * exp(-penalty)
        if draw >= probability:
            courier.next_at = at
            self.make_available(at, courier)
            self.retry(at, order)
            return
        self.confirm(at, order, courier)

    def confirm(self, at, order, courier):
        self.assign(at, order)
        courier.state = CourierState.TO_STORE
        courier.next_at = float("inf")
        courier.trips += 1
        store_at = at + self.inbound(courier)
        earliest = max(store_at, order.ready)
        direct = self.pickup + self.walk("store", order.destination) + self.drop
        slack = min(order.at + self.limit, self.end) - earliest - direct
        hold = max(0, min(self.c.batch_wait, self.c.extra, slack)) if self.c.max_batch > 1 else 0
        trip = Trip(courier, at, store_at, earliest + hold, order, [order])
        self.holding[courier.id] = trip
        self.trips.append(trip)
        self.schedule(store_at, self.arrive_store, courier)
        self.schedule(trip.pickup_at, self.dispatch, trip)

    def assign(self, at, order):
        order.matched = at
        del self.pending[order.request.id]
        if order.ready is None:
            self.cook(order, at)

    def arrive_store(self, at, courier):
        courier.state = CourierState.PICKUP_WAIT

    def itinerary(self, orders, at):
        stops = []
        previous = "store"
        for order in orders:
            at += self.walk(previous, order.destination) + self.drop
            stops.append(at)
            previous = order.destination
        return stops

    def best_route(self, trip, orders):
        depart = trip.pickup_at + self.pickup
        best = None
        for route in permutations(orders):
            times = self.itinerary(route, depart)
            if all(
                time <= min(order.at + self.limit, self.end)
                and time <= max(trip.store_at, order.ready, order.matched) + self.pickup
                + self.walk("store", order.destination) + self.drop + self.c.extra + 1e-9
                for order, time in zip(route, times)
            ):
                key = (sum(times), times[-1], times[route.index(trip.anchor)])
                if best is None or key < best[0]:
                    best = key, route, times
        return best

    def can_join(self, order, trip, at):
        if at > trip.pickup_at:
            return False
        # Preview only the queue that exists now. Use a virtual order when cooking is deferred.
        ready = order.ready if order.ready is not None else self.kitchen.ready(at, order.cooking_draw, commit=False)
        if ready > trip.pickup_at:
            return False
        preview = Order(order.request, order.cooking_draw, matched=at, ready=ready)
        return self.best_route(trip, [*trip.orders, preview]) is not None

    def join(self, at, order, trip):
        self.assign(at, order)
        trip.orders.append(order)

    def dispatch(self, at, trip):
        del self.holding[trip.courier.id]
        # Only uncommitted, already received orders can be added. Same destination first.
        if len(trip.orders) < self.c.max_batch:
            candidates = sorted(self.pending.values(), key=lambda o: (o.destination != trip.anchor.destination, o.at))
            for order in candidates:
                if not order.offered and self.can_join(order, trip, at):
                    self.join(at, order, trip)
                    if len(trip.orders) == self.c.max_batch:
                        break
        if len(trip.orders) > 1:
            _, route, times = self.best_route(trip, trip.orders)
            trip.orders = list(route)
        else:
            times = self.itinerary(trip.orders, at + self.pickup)
        trip.depart = at + self.pickup
        trip.handoffs = times
        trip.courier.state = CourierState.DELIVERING
        for i, (order, handoff) in enumerate(zip(trip.orders, times)):
            self.schedule(handoff, self.handoff, trip, order, i)
        self.schedule(times[-1], self.complete, trip)

    def handoff(self, at, trip, order, index):
        order.handoff = at
        # Attribute parallel processing to the branch that determines pickup readiness.
        courier_ready = max(order.matched, trip.store_at)
        if order.ready >= courier_ready:
            match = order.enqueued - order.at
            cook = order.ready - order.enqueued
            inbound = 0
        else:
            match = order.matched - order.at
            cook = 0
            inbound = courier_ready - order.matched
        ready = max(order.ready, courier_ready)
        order.components = {
            "match": match, "cook": cook, "pickup": self.pickup,
            "batch": trip.pickup_at - ready,
            "walk": inbound + at - trip.depart - self.drop * (index + 1),
            "handoff": self.drop * (index + 1),
        }

    def complete(self, at, trip):
        courier = trip.courier
        courier.location = trip.orders[-1].destination
        courier.state = CourierState.COMPLETE
        rng = Random(f"{self.seed}:rejoin:{courier.id}:{courier.trips}")
        trip.rejoin_eligible = self.c.registered is not None and courier.trips < self.c.max_trips
        if trip.rejoin_eligible and rng.random() < self.c.rejoin:
            courier.next_at = at + self.cfg.supply["rejoin_delay"]
            trip.rejoined = True
            self.schedule(courier.next_at, self.make_available, courier)
        else:
            courier.state = CourierState.OFFLINE

    def run(self, ordinary, requests):
        for i in range(len(self.rosters)):
            if self.couriers:
                self.schedule(i * 30, self.update_availability, i)
        for at, draw, migrated in ordinary:
            self.schedule(at, self.ordinary, draw, migrated)
        for request, draw in requests:
            self.schedule(request.at, self.receive, Order(request, draw))
        while self.events:
            at, _, process, payload = heappop(self.events)
            if at > self.end:
                break
            process(at, *payload)
        return Day(self.orders, self.trips, self.ordinary_waits, self.control_waits,
                   self.paired_control_waits, list(map(len, self.rosters)))
