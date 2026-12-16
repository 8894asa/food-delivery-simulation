from dataclasses import replace
from unittest import TestCase

from campus_delivery_sim.analysis.animation import DESTINATION, DROPOFF, STORE, _frame_times, build_passerby_motions
from campus_delivery_sim.analysis.metrics import summarize
from campus_delivery_sim.config import SimulationConfig, TrafficPeriod
from campus_delivery_sim.models.courier import Trip
from campus_delivery_sim.models.location import CampusMap
from campus_delivery_sim.models.order import DeliveryRequest
from campus_delivery_sim.simulation.arrivals import SimulationInputs, generate_inputs
from campus_delivery_sim.simulation.engine import OfferOutcome, simulate


class SimulationTest(TestCase):
    def setUp(self) -> None:
        campus = CampusMap(
            areas={"store": "central", "path": "central", "near": "north", "beyond": "north", "far": "north"},
            links=(("store", "path", 1), ("path", "near", 2), ("near", "beyond", 2), ("path", "far", 8)),
        )
        self.config = SimulationConfig(
            campus=campus,
            store_location="store",
            passage_location="path",
            end_minute=30,
            extra_time_limit_minutes=3,
            acceptance_probability=1,
            baseline_participation_probability=1,
        )

    def test_passerby_after_cooking_can_take_a_waiting_order(self) -> None:
        inputs = SimulationInputs(
            (DeliveryRequest("delivery", 0, "near"),),
            (
                Trip("early", 1, "passerby", "path", "beyond"),
                Trip("late", 3, "passerby", "path", "beyond"),
            ),
        )

        result = simulate(self.config, inputs, "with-passersby")

        (order,) = result.orders
        self.assertEqual(order.ready_at, 2)
        self.assertIsNotNone(order.delivery)
        self.assertEqual(order.delivery.courier_id, "late")
        self.assertEqual(order.delivery.leave_store_at, 4.5)
        self.assertEqual(order.delivery.delivered_at, 8)
        self.assertEqual(order.delivery.original_destination_arrival_at, 10)
        self.assertEqual(order.delivery.additional_minutes, 3)
        self.assertEqual(summarize(result).completed_by_passersby, 1)
        self.assertEqual(result.passerby_decisions["early"].outcome, OfferOutcome.NO_WAITING_ORDER)
        self.assertEqual(result.passerby_decisions["late"].outcome, OfferOutcome.ACCEPTED)
        self.assertEqual(order.assigned_at, 3)

    def test_replays_every_passerby_with_actual_handoff_and_destination_times(self) -> None:
        inputs = SimulationInputs(
            (DeliveryRequest("delivery", 0, "near"),),
            (
                Trip("direct", 1, "passerby", "path", "beyond"),
                Trip("delivery", 3, "passerby", "path", "beyond"),
                Trip("instant", 3.111, "passerby", "path", "path"),
            ),
        )

        result = simulate(self.config, inputs, "with-passersby")
        motions = build_passerby_motions(self.config, inputs, result)

        self.assertEqual([motion.trip_id for motion in motions], ["direct", "delivery", "instant"])
        direct, delivery, instant = motions
        self.assertFalse(direct.delivers)
        self.assertAlmostEqual(direct.position_at(3), 0.5)
        self.assertTrue(delivery.delivers)
        self.assertIsNone(delivery.position_at(2.9))
        self.assertEqual(delivery.position_at(4.25), STORE)
        self.assertEqual(delivery.position_at(7.75), DROPOFF)
        self.assertEqual(delivery.position_at(10), DESTINATION)
        self.assertIsNone(delivery.position_at(10.1))
        times = _frame_times(motions, result.end_minute)
        self.assertEqual((times[0], times[-1]), (0, result.end_minute))
        self.assertIn(instant.times[0], times)
        self.assertEqual(instant.position_at(instant.times[0]), DESTINATION)

    def test_large_detour_stays_unassigned_even_with_certain_acceptance(self) -> None:
        inputs = SimulationInputs(
            (DeliveryRequest("delivery", 0, "far"),),
            (Trip("passerby", 3, "passerby", "path", "near"),),
        )

        limited = simulate(self.config, inputs, "with-passersby")
        relaxed = simulate(replace(self.config, extra_time_limit_minutes=20), inputs, "with-passersby")

        self.assertIsNone(limited.orders[0].order.assigned_courier_id)
        self.assertEqual(summarize(limited).waiting_for_courier_at_end, 1)
        decision = limited.passerby_decisions["passerby"]
        self.assertEqual((decision.outcome, decision.order_id, decision.additional_minutes),
                         (OfferOutcome.DETOUR_TOO_LONG, "delivery", 19))
        self.assertEqual(relaxed.orders[0].order.assigned_courier_id, "passerby")

        # このシードの最初の抽選は当たり、2回目は外れ。寄り道の大きい人には抽選もしない。
        with_later_candidate = replace(inputs, trips=(*inputs.trips, Trip("later", 4, "passerby", "path", "far")))
        config = replace(self.config, acceptance_probability=0.5)
        result = simulate(config, with_later_candidate, "with-passersby", seed=0)
        self.assertEqual(result.orders[0].order.assigned_courier_id, "later")

    def test_passing_does_not_enqueue_a_personal_order(self) -> None:
        inputs = SimulationInputs(
            (DeliveryRequest("delivery", 1, "near"),),
            (
                Trip("passerby", 0, "passerby", "path", "near"),
                Trip("visitor", 0, "visitor", "store", "near"),
            ),
        )

        for mode in ("baseline", "with-passersby"):
            with self.subTest(mode=mode):
                result = simulate(self.config, inputs, mode)
                self.assertEqual(result.visitor_orders, 1)
                self.assertEqual(result.orders[0].ready_at, 4)

    def test_cooked_order_matches_visitor_waiting_for_their_own_order(self) -> None:
        inputs = SimulationInputs(
            (DeliveryRequest("delivery", 0, "near"),),
            (Trip("visitor", 1, "visitor", "store", "beyond"),),
        )
        config = replace(self.config, extra_time_limit_minutes=1)

        new = simulate(config, inputs, "with-passersby")
        baseline = simulate(config, inputs, "baseline")

        plan = new.orders[0].delivery
        self.assertIsNotNone(plan)
        self.assertEqual(plan.leave_store_at, 4.5)
        self.assertEqual(plan.additional_minutes, 1)
        self.assertEqual(summarize(new).completed_by_visitors, 1)
        self.assertIsNone(baseline.orders[0].delivery)

    def test_baseline_reserves_a_visitor_when_order_is_placed(self) -> None:
        inputs = SimulationInputs(
            (DeliveryRequest("delivery", 1, "near"),),
            (Trip("visitor", 0, "visitor", "store", "near"),),
        )

        baseline = simulate(self.config, inputs, "baseline")
        new = simulate(self.config, inputs, "with-passersby")

        self.assertEqual(baseline.orders[0].delivery.delivered_at, 11.5)
        self.assertIsNone(new.orders[0].delivery)

    def test_counts_only_delivery_completed_by_end_and_leaves_other_orders_waiting(self) -> None:
        config = replace(self.config, end_minute=5)
        inputs = SimulationInputs(
            (
                DeliveryRequest("first", 0, "near"),
                DeliveryRequest("second", 0, "near"),
                DeliveryRequest("third", 0, "near"),
            ),
            (Trip("passerby", 4, "passerby", "path", "near"),),
        )

        result = simulate(config, inputs, "with-passersby")
        metrics = summarize(result)

        self.assertEqual(result.orders[0].order.assigned_courier_id, "passerby")
        self.assertIsNone(result.orders[1].order.assigned_courier_id)
        self.assertEqual(metrics.waiting_for_courier_at_end, 1)
        self.assertEqual(metrics.completed_by_passersby, 0)
        self.assertEqual(metrics.undelivered_rate, 1)
        self.assertIsNone(metrics.mean_delivery_minutes)

    def test_rejection_leaves_order_available_to_later_candidates(self) -> None:
        config = replace(self.config, acceptance_probability=0.5)
        inputs = SimulationInputs(
            (DeliveryRequest("delivery", 0, "near"),),
            (
                Trip("first", 2, "passerby", "path", "near"),
                Trip("second", 3, "passerby", "path", "near"),
            ),
        )

        accepted = simulate(config, inputs, "with-passersby", seed=1)

        self.assertEqual(accepted.orders[0].order.assigned_courier_id, "second")
        self.assertEqual(accepted.passerby_decisions["first"].outcome, OfferOutcome.DECLINED)
        self.assertEqual(accepted.passerby_decisions["second"].outcome, OfferOutcome.ACCEPTED)
        self.assertEqual(summarize(accepted).completed_by_passersby, 1)

    def test_records_area_mismatch_at_the_time_a_passerby_passes(self) -> None:
        inputs = SimulationInputs(
            (DeliveryRequest("delivery", 0, "near"),),
            (Trip("passerby", 3, "passerby", "path", "near", home_area_id="south"),),
        )

        result = simulate(self.config, inputs, "with-passersby")
        decision = result.passerby_decisions["passerby"]

        self.assertEqual(decision.outcome, OfferOutcome.AREA_MISMATCH)
        self.assertEqual(decision.order_id, "delivery")
        self.assertIsNone(decision.additional_minutes)

    def test_changing_passerby_volume_preserves_order_and_visitor_inputs(self) -> None:
        period = TrafficPeriod(
            start_minute=0,
            end_minute=30,
            delivery_orders_per_hour=10,
            visitors_per_hour=10,
            passersby_per_hour=60,
            delivery_destinations={"near": 1},
            visitor_destinations={"near": 1},
            passerby_destinations={"beyond": 1},
        )
        busy = generate_inputs(replace(self.config, periods=(period,)), seed=42)
        empty = generate_inputs(
            replace(self.config, periods=(replace(period, passersby_per_hour=0),)), seed=42
        )

        self.assertEqual(busy.orders, empty.orders)
        self.assertEqual(tuple(trip for trip in busy.trips if trip.kind == "visitor"), empty.trips)
        self.assertGreater(len(busy.trips), len(empty.trips))
        self.assertEqual(len({trip.id for trip in busy.trips}), len(busy.trips))

    def test_only_passersby_continue_after_reception_closes(self) -> None:
        closing = 5
        period = TrafficPeriod(
            start_minute=0,
            end_minute=closing,
            delivery_orders_per_hour=120,
            visitors_per_hour=120,
            passersby_per_hour=60,
            delivery_destinations={"near": 1},
            visitor_destinations={"near": 1},
            passerby_destinations={"beyond": 1},
        )
        config = replace(self.config, periods=(period,))
        before_closing = generate_inputs(replace(config, end_minute=closing), seed=42)
        through_observation = generate_inputs(config, seed=42)

        self.assertEqual(through_observation.orders, before_closing.orders)
        self.assertEqual(tuple(trip for trip in through_observation.trips if trip.at < closing), before_closing.trips)
        later_trips = [trip for trip in through_observation.trips if trip.at >= closing]
        self.assertTrue(later_trips)
        self.assertTrue(all(
            trip.kind == "passerby" and trip.destination == "beyond" and trip.at < config.end_minute
            for trip in later_trips
        ))
