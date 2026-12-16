"""注文の進み方、通行時の判断、移動を同じ時刻で再生する。"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import accumulate
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from ..config import SimulationConfig
from ..models.courier import TripKind
from ..simulation.arrivals import SimulationInputs
from ..simulation.engine import OfferDecision, OfferOutcome, SimulatedOrder, SimulationResult

if TYPE_CHECKING:
    from PIL.Image import Image


PASSAGE, STORE, DROPOFF, DESTINATION = 0.0, 0.27, 0.64, 1.0
MINUTES_PER_SECOND = 4 / 3


def _order_times(state: SimulatedOrder) -> tuple[float, ...]:
    if state.delivery is None or state.assigned_at is None:
        return state.request.at, state.ready_at
    return (
        state.request.at, state.ready_at, state.assigned_at,
        state.delivery.leave_store_at, state.delivery.delivered_at,
    )


def _decision_description(decision: OfferDecision, limit: float, japanese: bool) -> tuple[str, str]:
    order = decision.order_id.removeprefix("order-") if decision.order_id else ""
    match decision.outcome:
        case OfferOutcome.NO_WAITING_ORDER:
            return ("そのまま直行", "引受待ちの注文がない") if japanese else ("Walks directly", "No order is waiting for a courier")
        case OfferOutcome.AREA_MISMATCH:
            return ("そのまま直行", f"注文 {order} の配達先と所属エリアが合わない") if japanese else (
                "Walks directly", f"Order {order}: destination and courier areas differ"
            )
        case OfferOutcome.DETOUR_TOO_LONG:
            return ("そのまま直行", f"注文 {order} の追加 {decision.additional_minutes:g} 分が上限 {limit:g} 分を超える") if japanese else (
                "Walks directly", f"Order {order}: {decision.additional_minutes:g} extra min exceeds the {limit:g} min limit"
            )
        case OfferOutcome.DECLINED:
            return ("そのまま直行", f"注文 {order} は条件内。引受の抽選は不成立") if japanese else (
                "Walks directly", f"Order {order} qualifies. The acceptance draw fails"
            )
        case OfferOutcome.ACCEPTED:
            return (f"注文 {order} を引受", f"追加 {decision.additional_minutes:g} 分 / 上限 {limit:g} 分。店舗へ向かう") if japanese else (
                f"Accepts order {order}", f"{decision.additional_minutes:g} extra min / {limit:g} min limit. Heads to the store"
            )


@dataclass(frozen=True)
class TripMotion:
    trip_id: str
    delivers: bool
    times: tuple[float, ...]
    positions: tuple[float, ...]
    kind: TripKind = "passerby"

    def position_at(self, minute: float) -> float | None:
        if not self.times[0] <= minute <= self.times[-1]:
            return None
        right = bisect_right(self.times, minute)
        if right == len(self.times):
            return self.positions[-1]
        left = right - 1
        fraction = (minute - self.times[left]) / (self.times[right] - self.times[left])
        return self.positions[left] + fraction * (self.positions[right] - self.positions[left])


def build_passerby_motions(
    config: SimulationConfig, inputs: SimulationInputs, result: SimulationResult
) -> tuple[TripMotion, ...]:
    """引受を再抽選せず、シミュレーションの入力と配達時刻を使う。"""
    deliveries = {
        state.delivery.courier_id: (state.request.destination, state.delivery)
        for state in result.orders
        if state.delivery is not None and state.delivery.courier_kind == "passerby"
    }
    walk = config.campus.walk
    store = config.store_location
    motions = []
    for trip in inputs.trips:
        if trip.kind != "passerby":
            continue
        delivery = deliveries.get(trip.id)
        if delivery is None:
            arrives_at = trip.at + walk(trip.current_location, trip.destination)
            motions.append(TripMotion(trip.id, False, (trip.at, arrives_at), (PASSAGE, DESTINATION)))
            continue

        destination, plan = delivery
        motions.append(TripMotion(
            trip_id=trip.id,
            delivers=True,
            times=(
                trip.at,
                trip.at + walk(trip.current_location, store),
                plan.leave_store_at,
                plan.leave_store_at + walk(store, destination),
                plan.delivered_at,
                plan.original_destination_arrival_at,
            ),
            positions=(PASSAGE, STORE, STORE, DROPOFF, DROPOFF, DESTINATION),
        ))
    return tuple(motions)


def build_visitor_motions(
    config: SimulationConfig, inputs: SimulationInputs, result: SimulationResult
) -> tuple[TripMotion, ...]:
    deliveries = {
        state.delivery.courier_id: (state.request.destination, state.delivery)
        for state in result.orders
        if state.delivery is not None and state.delivery.courier_kind == "visitor"
    }
    motions = []
    for trip in inputs.trips:
        if trip.kind != "visitor" or trip.id not in result.visitor_ready_times:
            continue
        delivery = deliveries.get(trip.id)
        if delivery is None:
            leaves_at = result.visitor_ready_times[trip.id]
            arrives_at = leaves_at + config.campus.walk(config.store_location, trip.destination)
            motions.append(TripMotion(trip.id, False, (leaves_at, arrives_at), (STORE, DESTINATION), "visitor"))
            continue

        destination, plan = delivery
        reaches_dropoff = plan.leave_store_at + config.campus.walk(config.store_location, destination)
        motions.append(TripMotion(
            trip_id=trip.id, delivers=True,
            times=(plan.leave_store_at, reaches_dropoff, plan.delivered_at, plan.original_destination_arrival_at),
            positions=(STORE, DROPOFF, DROPOFF, DESTINATION), kind="visitor",
        ))
    return tuple(motions)


def _frame_times(
    motions: tuple[TripMotion, ...], end_minute: float, events: Iterable[float] = ()
) -> list[float]:
    intervals = ceil(min(450, end_minute * 3))
    # 通行が短くても、各通行人の出現時刻を少なくとも1フレーム含める。
    times = {motion.times[0] for motion in motions if motion.times[0] <= end_minute}
    times.update(at for at in events if 0 <= at <= end_minute)
    times.update(end_minute * (index / intervals) for index in range(intervals + 1))
    return sorted(times)


def _place_in_lane(motions: Iterator[TripMotion]) -> tuple[list[tuple[int, TripMotion]], int]:
    """同時に通行する点の上下をずらし、移動中の高さを固定する。"""
    occupied_until: list[tuple[float, int]] = []
    placements = []
    count = 0
    for motion in sorted(motions, key=lambda motion: motion.times[0]):
        if occupied_until and occupied_until[0][0] < motion.times[0]:
            _, row = heappop(occupied_until)
        else:
            row = count
            count += 1
        placements.append((row, motion))
        heappush(occupied_until, (motion.times[-1], row))
    return placements, count


def _event_holds(inputs: SimulationInputs, result: SimulationResult) -> dict[float, int]:
    """主要な出来事では、表示を読めるようにGIFの再生を一時的に止める。"""
    holds: dict[float, int] = {}
    seen = set()
    passersby = sorted((trip for trip in inputs.trips if trip.kind == "passerby"), key=lambda trip: trip.at)
    for trip in passersby:
        decision = result.passerby_decisions.get(trip.id)
        if decision is not None and decision.outcome not in seen:
            seen.add(decision.outcome)
            holds[trip.at] = 1400

    visitor_shown = False
    for state in result.orders:
        plan = state.delivery
        if plan is not None and state.assigned_at is not None and (plan.courier_kind == "passerby" or not visitor_shown):
            _, ready, assigned, picked_up, delivered = _order_times(state)
            for at, duration in ((ready, 850), (assigned, 1400), (picked_up, 700), (delivered, 1100)):
                holds[at] = max(duration, holds.get(at, 0))
            visitor_shown |= plan.courier_kind == "visitor"
    return holds


def _render_frames(
    config: SimulationConfig,
    inputs: SimulationInputs,
    result: SimulationResult,
    motions: tuple[TripMotion, ...],
    times: list[float],
) -> Iterator[Image]:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as error:
        raise ImportError(
            "アニメーション出力には Pillow が必要です。pip install '.[animation]' を実行してください"
        ) from error

    font_path = next((path for path in (
        Path("/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("C:/Windows/Fonts/meiryo.ttc"),
    ) if path.is_file()), None)

    def words(japanese: str, english: str) -> str:
        return japanese if font_path is not None else english

    def font(size: int):
        if font_path is not None:
            return ImageFont.truetype(str(font_path), size)
        return ImageFont.load_default(size=size)

    width = 920
    left, right = 34, width - 34
    end_minute = result.end_minute

    def x(position: float) -> int:
        return round(left + (right - left) * position)

    delivery, delivery_rows = _place_in_lane(motion for motion in motions if motion.delivers)
    direct, direct_rows = _place_in_lane(motion for motion in motions if not motion.delivers)
    arrivals = {trip.id: trip.at for trip in inputs.trips}
    store_waits = [(arrivals[motion.trip_id], motion.times[0], motion.trip_id) for motion in motions if motion.kind == "visitor"]
    slots_per_row = 42
    wait_events = sorted(event for arrived, leaves, _ in store_waits for event in ((arrived, 1), (leaves, -1)))
    peak_waiting = max(accumulate(change for _, change in wait_events), default=0)
    waiting_rows = max(1, ceil(peak_waiting / slots_per_row))
    delivery_top = 435 + (waiting_rows - 1) * 13
    direct_top = delivery_top + 63 + max(1, delivery_rows) * 10
    footer = direct_top + 62 + max(1, direct_rows) * 10
    background, ink, muted, guide, delivery_color, direct_color, panel, soft_teal, amber, soft_blue = range(10)
    base = Image.new("P", (width, footer + 50), color=background)
    base.putpalette([
        246, 248, 251, 18, 29, 44, 68, 83, 104, 195, 206, 220, 11, 104, 83,
        39, 88, 160, 255, 255, 255, 227, 244, 239, 130, 77, 18, 231, 239, 251,
    ])
    draw = ImageDraw.Draw(base)
    title_font, number_font = font(29), font(26)
    label_font, small_font = font(18), font(15)
    draw.text((left, 20), words("学内ついで配達の再生", "Campus delivery replay"), font=title_font, fill=ink, anchor="lt")
    draw.text((left, 64), words("配達注文の状態", "Delivery orders by stage"), font=small_font, fill=muted, anchor="lt")

    order_stages = (
        words("調理待ち・中", "Preparing"), words("引受待ち", "Awaiting courier"),
        words("引受済・受取前", "Awaiting pickup"), words("配達中", "Out for delivery"), words("配達完了", "Delivered"),
    )
    count_positions = [left + round((right - left) * i / len(order_stages)) for i in range(len(order_stages))]
    for stage, cell_x in zip(order_stages, count_positions):
        draw.rounded_rectangle((cell_x, 86, cell_x + 155, 145), radius=6, fill=panel)
        draw.text((cell_x + 12, 95), stage, font=small_font, fill=muted, anchor="lt")

    draw.rounded_rectangle((left, 237, right, 364), radius=8, fill=panel)
    milestone_positions = [left + 33, left + 202, left + 374, left + 546, left + 730]
    milestone_names = (
        words("注文受付", "Ordered"), words("調理完了", "Ready"), words("引受", "Accepted"),
        words("店舗で受取", "Picked up"), words("配達先で受渡", "Handed over"),
    )
    stage_descriptions = (
        words("店舗の調理キューに入った", "The order enters the kitchen queue"),
        words("料理ができた。運ぶ人を待っている", "The food is ready and waiting for a courier"),
        words("運ぶ人が決まった。店舗での受取を待っている", "A courier is assigned. The food is still at the store"),
        words("料理を受け取った。配達先へ向かっている", "The courier has picked up the food and is heading to the drop-off"),
        words("料理を渡した。この注文が配達完了に数えられる", "Handover is complete. This order now counts as delivered"),
    )
    draw.line((milestone_positions[0], 311, milestone_positions[-1], 311), fill=guide, width=2)
    for position, name in zip(milestone_positions, milestone_names):
        draw.text((position, 321), name, font=small_font, fill=ink, anchor="lt")

    draw.text((left, 377), words("店舗で待つ来店者", "Visitors waiting at the store"), font=label_font, fill=ink, anchor="lt")
    draw.ellipse((right - 203, 381, right - 195, 389), fill=ink)
    draw.text((right - 189, 377), words("通行人", "Passerby"), font=small_font, fill=ink, anchor="lt")
    draw.rectangle((right - 97, 381, right - 89, 389), fill=ink)
    draw.text((right - 83, 377), words("来店者", "Visitor"), font=small_font, fill=ink, anchor="lt")
    draw.rounded_rectangle((left, 402, right, delivery_top - 9), radius=6, fill=panel)

    for top, name, color, stops in (
        (delivery_top, words("配達を引き受けた人", "People making a delivery"), delivery_color, (
            (PASSAGE, words("店の前を通過", "Passage")), (STORE, words("店舗", "Store")),
            (DROPOFF, words("配達先", "Drop-off")), (DESTINATION, words("本来の行き先", "Original destination")),
        )),
        (direct_top, words("本来の行き先へ直行する人", "People walking directly"), direct_color, (
            (PASSAGE, words("店の前を通過", "Passage")), (STORE, words("店舗", "Store")),
            (DESTINATION, words("本来の行き先", "Original destination")),
        )),
    ):
        draw.text((left, top), name, font=label_font, fill=color, anchor="lt")
        draw.line((left, top + 45, right, top + 45), fill=guide, width=2)
        for position, label in stops:
            draw.line((x(position), top + 41, x(position), top + 49), fill=muted, width=2)
            anchor = "lt" if position == PASSAGE else "rt" if position == DESTINATION else "mt"
            draw.text((x(position), top + 24), label, anchor=anchor, font=small_font, fill=ink)

    order_times = [_order_times(state) for state in result.orders]
    order_index = {state.request.id: index for index, state in enumerate(result.orders)}
    order_events = sorted((at, index) for index, sequence in enumerate(order_times) for at in sequence)
    passerby_orders = sorted(
        (order_times[index][2], index) for index, state in enumerate(result.orders)
        if state.delivery is not None and state.delivery.courier_kind == "passerby" and state.assigned_at is not None
    )
    passing = sorted(
        (trip for trip in inputs.trips if trip.id in result.passerby_decisions), key=lambda trip: trip.at
    )
    personal_orders = [
        (trip.at, result.visitor_ready_times[trip.id]) for trip in inputs.trips
        if trip.kind == "visitor" and trip.id in result.visitor_ready_times
    ]

    for minute in times:
        frame = base.copy()
        draw = ImageDraw.Draw(frame)
        order_phases = [bisect_right(sequence, minute) - 1 for sequence in order_times]
        counts = [order_phases.count(stage) for stage in range(len(order_stages))]
        people_waiting = sum(arrived <= minute < ready for arrived, ready in personal_orders)
        draw.text((right, 26), words(f"経過 {minute:.1f} / {end_minute:g} 分", f"{minute:.1f} / {end_minute:g} min"),
                  font=label_font, fill=ink, anchor="rt")
        draw.text((right, 64), words(f"来店者の本人注文の調理待ち・中  {people_waiting} 件", f"Personal orders in kitchen  {people_waiting}"),
                  font=small_font, fill=muted, anchor="rt")
        for stage, (cell_x, count) in enumerate(zip(count_positions, counts)):
            color = amber if stage == 1 and count else delivery_color if stage == 4 and count else ink
            draw.text((cell_x + 12, 114), str(count), font=number_font, fill=color, anchor="lt")

        passage_index = bisect_right(passing, minute, key=lambda trip: trip.at) - 1
        last_trip = passing[passage_index] if passage_index >= 0 else None
        decision = result.passerby_decisions[last_trip.id] if last_trip is not None else None
        accepted = decision is not None and decision.outcome == OfferOutcome.ACCEPTED
        draw.rounded_rectangle((left, 156, right, 226), radius=7, fill=soft_teal if accepted else soft_blue)
        if last_trip is not None and decision is not None:
            person = last_trip.id.removeprefix("passerby-")
            title, description = _decision_description(decision, config.extra_time_limit_minutes, font_path is not None)
            who = words(f"{last_trip.at:.1f} 分  通行人 {person} が通過（行き先 {last_trip.destination}）",
                        f"{last_trip.at:.1f} min  Passerby {person} passes the store (bound for {last_trip.destination})")
            draw.text((left + 14, 165), who, font=small_font, fill=muted, anchor="lt")
            draw.text((left + 14, 191), f"{title}  ｜  {description}", font=label_font,
                      fill=delivery_color if accepted else ink, anchor="lt")
        else:
            draw.text((left + 14, 176), words("店舗前を通る人を待っています", "Waiting for the first passerby"),
                      font=label_font, fill=muted, anchor="lt")

        focus = None
        matched_index = bisect_right(passerby_orders, minute, key=lambda entry: entry[0]) - 1
        if matched_index >= 0:
            _, index = passerby_orders[matched_index]
            if minute <= order_times[index][-1] + 3:
                focus = index
        if focus is None and decision is not None and last_trip is not None and minute - last_trip.at < 0.75:
            focus = order_index.get(decision.order_id) if decision.order_id is not None else None
        latest_event_index = bisect_right(order_events, minute, key=lambda entry: entry[0]) - 1
        if focus is None and latest_event_index >= 0:
            focus = order_events[latest_event_index][1]

        focused_courier = None
        if focus is None:
            title = words("最初の配達注文を待っています", "Waiting for the first delivery order")
        else:
            order = result.orders[focus]
            sequence = order_times[focus]
            stage = order_phases[focus]
            identifier = order.request.id.removeprefix("order-")
            title = words(f"注文 {identifier} を追う  ·  配達先 {order.request.destination}",
                          f"Following order {identifier}  ·  Drop-off {order.request.destination}")
            plan = order.delivery
            if plan is not None and stage >= 2:
                focused_courier = plan.courier_id
                kind = words("通行人", "Passerby") if plan.courier_kind == "passerby" else words("来店者", "Visitor")
                title += f"  ·  {kind} {plan.courier_id.split('-', 1)[-1]}"
            if stage >= 0:
                draw.text((left + 14, 278), stage_descriptions[stage], font=small_font,
                          fill=delivery_color if stage >= 2 else muted, anchor="lt")
                draw.line((milestone_positions[0], 311, milestone_positions[stage], 311), fill=delivery_color, width=3)
            for index, position in enumerate(milestone_positions):
                marker_color = delivery_color if index <= stage else guide
                radius = 6 if index == stage else 4
                draw.ellipse((position - radius, 311 - radius, position + radius, 311 + radius), fill=marker_color)
                timestamp = words(f"{sequence[index]:.1f} 分", f"{sequence[index]:.1f} min") if index <= stage else "–"
                draw.text((position, 344), timestamp, font=small_font, fill=muted, anchor="lt")
        draw.text((left + 14, 251), title, font=label_font, fill=ink, anchor="lt")

        in_store = [trip_id for arrived, leaves, trip_id in store_waits if arrived <= minute < leaves]
        for index, trip_id in enumerate(in_store):
            row, column = divmod(index, slots_per_row)
            center_x, center_y = left + 13 + column * 18, 414 + row * 13
            color = delivery_color if trip_id == focused_courier else ink
            draw.rectangle((center_x - 4, center_y - 4, center_x + 4, center_y + 4), fill=color)
            if trip_id == focused_courier:
                draw.ellipse((center_x - 7, center_y - 7, center_x + 7, center_y + 7), outline=color)
        draw.text((right - 12, 406), words(f"{len(in_store)} 人", f"{len(in_store)} waiting"), font=small_font, fill=muted, anchor="rt")

        active = 0
        for top, color, lane in ((delivery_top, delivery_color, delivery), (direct_top, direct_color, direct)):
            for row, motion in lane:
                position = motion.position_at(minute)
                if position is not None:
                    active += 1
                    center_x, center_y = x(position), top + 53 + row * 10
                    marker = draw.rectangle if motion.kind == "visitor" else draw.ellipse
                    marker((center_x - 4, center_y - 4, center_x + 4, center_y + 4), fill=color)
                    if motion.trip_id == focused_courier or (last_trip is not None and motion.trip_id == last_trip.id):
                        draw.ellipse((center_x - 7, center_y - 7, center_x + 7, center_y + 7), outline=color, width=1)

        draw.line((left, footer + 5, right, footer + 5), fill=guide, width=3)
        draw.line((left, footer + 5, x(minute / end_minute), footer + 5), fill=ink, width=3)
        completed_by_passersby = sum(
            phase == 4 and order.delivery is not None and order.delivery.courier_kind == "passerby"
            for phase, order in zip(order_phases, result.orders)
        )
        visitors = counts[-1] - completed_by_passersby
        draw.text((left, footer + 18), words(
            f"受渡完了  来店者 {visitors} 件  /  通行人 {completed_by_passersby} 件",
            f"Handed over  Visitors {visitors}  /  Passersby {completed_by_passersby}",
        ), font=label_font, fill=ink, anchor="lt")
        draw.text((right, footer + 18), words(f"移動・受渡中  {active} 人", f"Walking or handing over  {active}"),
                  anchor="rt", font=small_font, fill=muted)
        yield frame


def save_passerby_animation(
    config: SimulationConfig, inputs: SimulationInputs, result: SimulationResult, output: Path
) -> None:
    motions = build_passerby_motions(config, inputs, result) + build_visitor_motions(config, inputs, result)
    holds = _event_holds(inputs, result)
    events = [at for order in result.orders for at in _order_times(order)]
    events.extend(trip.at for trip in inputs.trips if trip.kind == "visitor")
    times = _frame_times(motions, result.end_minute, events)
    durations = [
        max(20, 10 * round(100 * (end - start) / MINUTES_PER_SECOND)) + holds.get(start, 0)
        for start, end in zip(times, times[1:])
    ]
    durations.append(2200)
    frames = _render_frames(config, inputs, result, motions, times)
    first = next(frames)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        staged = Path(temporary) / "animation.gif"
        first.save(staged, save_all=True, append_images=frames, duration=durations, loop=0)
        staged.replace(output)
