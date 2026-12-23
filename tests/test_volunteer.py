import unittest
from dataclasses import replace
from pathlib import Path

from campus_delivery_sim.analysis.volunteer_demand import arrivals, weights
from campus_delivery_sim.analysis.volunteer_finance import month_finance
from campus_delivery_sim.analysis.volunteer_metrics import order_counts, peak, ratio_interval
from campus_delivery_sim.analysis.volunteer_study import evaluate
from campus_delivery_sim.models.order import DeliveryRequest
from campus_delivery_sim.simulation.volunteer import KitchenQueue, VolunteerDay
from campus_delivery_sim.volunteer_config import load_settings


class VolunteerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_settings(Path("scenarios/volunteer-courier.toml"))

    def request(self, sequence, at, destination="rokkodai2"):
        return (DeliveryRequest(str(sequence), at, destination), 0)

    def simulate(self, requests, ordinary=(), **changes):
        c = replace(self.cfg.base, **changes)
        return VolunteerDay(self.cfg, c, 404, 0).run(ordinary, requests)

    def test_direct_route_and_nonoverlapping_breakdown(self):
        result = self.simulate([self.request(1, 0, "rokkodai1")], registered=None,
                               max_batch=1, duration_cv=0, orders_per_hour=60, parallel=1)
        order, = result.orders
        self.assertEqual(order.handoff, 20)
        self.assertAlmostEqual(sum(order.components.values()), order.handoff - order.at)
        self.assertEqual(order.components["cook"], 1)
        self.assertEqual(order.components["walk"], 18)
        self.assertEqual(self.cfg.walk("store", "rokkodai2", self.cfg.base), 7)
        self.assertEqual(self.cfg.walk("store", "tsurukabuto1", self.cfg.base), 14)
        self.assertEqual(self.cfg.walk("rokkodai1", "store", self.cfg.base), 23)

    def test_parallel_kitchen_preserves_aggregate_rate(self):
        for stations in (1, 2, 4):
            with self.subTest(stations=stations):
                c = replace(self.cfg.base, orders_per_hour=60, parallel=stations, duration_cv=0)
                kitchen = KitchenQueue(c)
                self.assertEqual(max(kitchen.ready(0, 0) for _ in range(60)), 60)

    def test_future_order_is_not_used_and_same_place_batch_uses_one_trip(self):
        args = dict(registered=None, max_batch=3, batch_wait=2, duration_cv=0)
        initial = self.simulate([self.request(1, 0), self.request(2, 0.1)], **args)
        later = self.simulate([self.request(1, 0), self.request(2, 0.1), self.request(3, 8)], **args)
        self.assertEqual(len(initial.trips), 1)
        self.assertEqual(len(initial.trips[0].orders), 2)
        self.assertEqual(initial.trips[0].handoffs, later.trips[0].handoffs)
        self.assertEqual(len(later.trips), 2)

    def test_batch_does_not_hold_past_deadline_and_drops_distant_stop(self):
        day = self.simulate([self.request(1, 0, "rokkodai1"), self.request(2, 1, "tsurukabuto1")],
                            registered=None, max_batch=3, batch_wait=10, extra=10, duration_cv=0)
        self.assertEqual(len(day.trips), 2)
        self.assertLessEqual(day.orders[0].handoff, 30)
        for order in day.orders:
            self.assertAlmostEqual(sum(order.components.values()), order.handoff - order.at)

    def test_restart_requires_walk_from_last_handoff_with_no_double_assignment(self):
        supply = dict(self.cfg.supply, response_minutes=[0, 0], near_store_minutes=[0, 0],
                      origin_weights={"near_store": 1}, availability=[1] * self.cfg.slots, accept150=1,
                      accept_decay_per_minute=0)
        cfg = replace(self.cfg, supply=supply)
        c = replace(cfg.base, registered=1, rejoin=1, max_trips=2, max_batch=1)
        engine = VolunteerDay(cfg, c, 401, 0)
        first, second, third = engine.run([], [self.request(1, 0), self.request(2, 1), self.request(3, 20)]).orders
        a, b = engine.trips
        self.assertEqual(a.courier.id, b.courier.id)
        self.assertGreaterEqual(b.assigned, a.finish)
        self.assertEqual(b.store_at - b.assigned, 12)
        self.assertIsNone(third.matched)
        self.assertEqual(peak(engine.trips, 0, 510, 510), 1)
        self.assertTrue(first.handoff and second.handoff)
        self.assertEqual(VolunteerDay(cfg, c, 402, 1).couriers[0].id, a.courier.id)

    def test_unmatched_food_and_acceptance_denominator(self):
        no_supply = dict(self.cfg.supply, availability=[0] * self.cfg.slots)
        cfg = replace(self.cfg, supply=no_supply)
        for mode, expected in (("none", (1, 0, 1)), ("supply", (0, 1, 0))):
            c = replace(cfg.base, admission=mode)
            result = VolunteerDay(cfg, c, 404, 0).run([], [self.request(1, 0)])
            counts, _ = order_counts(result.orders, cfg.service)
            self.assertEqual(counts["requests"], 1)
            self.assertEqual((counts["accepted"], counts["rejected"], counts["cooked_unmatched"]), expected)
        c = replace(cfg.base, cook="after")
        result = VolunteerDay(cfg, c, 404, 0).run([], [self.request(1, 0)])
        self.assertIsNone(result.orders[0].ready)

    def test_late_and_cutoff_orders_remain_in_denominator(self):
        day = self.simulate([self.request(1, 70, "rokkodai1"), self.request(2, 479, "rokkodai1")],
                            [(70, 0, False)] * 16, registered=None, orders_per_hour=60,
                            parallel=1, duration_cv=0, max_batch=1, walk_scale=1.7)
        counts, _ = order_counts(day.orders, self.cfg.service)
        self.assertEqual(counts["requests"], 2)
        self.assertEqual(counts["late_accepted"], 2)
        self.assertEqual(counts["within_deadline"], 0)
        self.assertEqual(counts["completed"], 1)

    def test_common_ordinary_arrivals_and_lunch_weights(self):
        for column in range(4):
            profile = weights(self.cfg, column)
            self.assertAlmostEqual(sum(profile[3:7]), 1)
            self.assertGreater(sum(profile[14:16]), 0)
        for fee in (150, 200):
            c = replace(self.cfg.base, fee=fee, fixed_demand=True)
            self.assertEqual(arrivals(self.cfg, c, 42), arrivals(self.cfg, replace(c, fee=150), 42))
        plain = replace(self.cfg.base, delivery_lunch=0)
        self.assertEqual(arrivals(self.cfg, plain, 42)[0], arrivals(self.cfg, self.cfg.base, 42)[0])

    def test_finance_order_income_trip_reward_and_payees(self):
        c = replace(self.cfg.base, fee=200, reward=150)
        row = month_finance(self.cfg, c, completed=3, paid_trips=1, payees=1)
        self.assertEqual(row["monthly_fee_income_yen"], 600)
        self.assertEqual(row["monthly_rewards_yen"], 150)
        self.assertEqual(row["monthly_payees"], 1)
        self.assertEqual(row["monthly_accounts_yen"], 200)
        with_product = month_finance(self.cfg, c, 3, 1, 1, product=1000)
        self.assertEqual(with_product["monthly_fee_income_yen"], 600)
        self.assertAlmostEqual(row["monthly_balance_yen"] - with_product["monthly_balance_yen"], 115.5)

    def test_success_interval_at_boundary_has_uncertainty(self):
        estimate, low, high = ratio_interval([10] * 300, [10] * 300)
        self.assertEqual((estimate, high), (1, 1))
        self.assertLess(low, 1)
        self.assertEqual(ratio_interval([0], [0]), (None, None, None))

    def test_months_keep_unique_ids_and_control_wait_is_paired(self):
        c = replace(self.cfg.base, registered=1, availability_scale=10, acceptance_scale=10)
        report = evaluate((self.cfg, c, 123, 40))
        months = [row for row in report["monthly"] if row["product_yen"] == 0 and row["maintenance_yen"] == 20000]
        self.assertEqual(len(months), 2)
        self.assertTrue(all(row["monthly_payees"] == 1 < row["monthly_paid_trips"] for row in months))
        control = evaluate((self.cfg, replace(c, delivery_lunch=0), 123, 20))
        self.assertEqual(control["summary"][0]["ordinary_increase_minutes"], 0)
        self.assertEqual(control["summary"][0]["mean_requests"], 0)
        self.assertIsNone(control["summary"][0]["rate_completed"])
