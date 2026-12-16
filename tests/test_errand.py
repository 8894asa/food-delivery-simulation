from dataclasses import replace
from decimal import Decimal
from unittest import TestCase

from campus_delivery_sim.analysis.errand_finance import monthly_finance
from campus_delivery_sim.analysis.errand_study import run_study
from campus_delivery_sim.config import AreaMatchingConfig, SimulationConfig, TrafficPeriod
from campus_delivery_sim.errand_config import DayProfile, ErrandConfig, FinanceConfig, Participation
from campus_delivery_sim.models.courier import Trip
from campus_delivery_sim.models.location import CampusMap
from campus_delivery_sim.models.order import DeliveryRequest
from campus_delivery_sim.simulation.arrivals import SimulationInputs
from campus_delivery_sim.simulation.errand import MissReason, simulate_errands


class ErrandTest(TestCase):
    def setUp(self) -> None:
        self.config = SimulationConfig(
            campus=CampusMap(
                {"store": "central", "path": "central", "north": "north", "south": "south"},
                (("store", "path", 1), ("path", "north", 2), ("path", "south", 2)),
            ),
            store_location="store", passage_location="path", end_minute=30,
        )
        self.settings = ErrandConfig(visitor=Participation(1, 1, 1), passerby=Participation(1, 1, 1))
        self.visitor = Trip("visitor", 0, "visitor", "store", "north")
        self.request = DeliveryRequest("first", 1, "north")

    def test_no_candidate_leaves_only_personal_orders_and_zero_service_revenue(self) -> None:
        settings = replace(self.settings, visitor=Participation(willingness=0))
        inputs = SimulationInputs((self.request,), (self.visitor,))
        result = simulate_errands(self.config, settings, inputs, include_passersby=False)

        self.assertEqual(result.orders[0].miss_reason, MissReason.NO_CANDIDATE)
        self.assertEqual(result.errand_kitchen_orders, 0)
        self.assertEqual(result.visitor_waits, {"visitor": 6.5})
        finance = self.finance(0)
        self.assertEqual(finance["monthly_service_revenue_yen"], 0)
        self.assertEqual(finance["monthly_payout_fees_yen"], 0)
        self.assertEqual(finance["monthly_rewards_yen"], 0)

    def test_same_time_requests_cannot_share_courier_and_meals_use_one_queue(self) -> None:
        later_visitor = replace(self.visitor, id="second visitor", at=1)
        # 1件目の依頼が成立する時点では、2人目は対象外の行き先に向かう。
        later_visitor = replace(later_visitor, destination="south")
        second = replace(self.request, id="second")
        inputs = SimulationInputs((self.request, second), (self.visitor, later_visitor))
        result = simulate_errands(self.config, self.settings, inputs, include_passersby=False)
        control = simulate_errands(self.config, self.settings, replace(inputs, orders=()), include_passersby=False)

        accepted, missed = result.orders
        self.assertEqual(accepted.courier, self.visitor)
        self.assertEqual(accepted.purchased_at, 4)
        self.assertEqual(accepted.ready_at, 8)
        self.assertEqual(missed.miss_reason, MissReason.ROUTE_MISMATCH)
        self.assertEqual(result.errand_kitchen_orders, 1)
        self.assertEqual(result.visitor_waits, {"visitor": 6.5, "second visitor": 9.5})
        self.assertEqual(control.visitor_waits, {"visitor": 6.5, "second visitor": 7.5})
        self.assertEqual(accepted.actual_additional_minutes(result.end_minute), 2.5)

    def test_already_purchased_personal_order_cannot_be_bundled(self) -> None:
        request = replace(self.request, at=4.5)
        result = simulate_errands(
            self.config, self.settings, SimulationInputs((request,), (self.visitor,)), include_passersby=False,
        )
        self.assertEqual(result.orders[0].miss_reason, MissReason.TIME_MISMATCH)
        self.assertEqual(result.errand_kitchen_orders, 0)

    def test_local_reception_and_declines_are_independent(self) -> None:
        inputs = SimulationInputs(
            (replace(self.request, destination="south"), replace(self.request, id="north")), (self.visitor,),
        )
        active = simulate_errands(self.config, self.settings, inputs, include_passersby=False)
        inactive = simulate_errands(
            self.config, replace(self.settings, visitor=Participation(1, 0, 1)), inputs, include_passersby=False,
        )
        declining = simulate_errands(
            self.config, replace(self.settings, visitor=Participation(1, 1, 0)), inputs, include_passersby=False,
        )
        self.assertEqual(active.orders[0].miss_reason, MissReason.ROUTE_MISMATCH)
        self.assertEqual(active.orders[1].courier, self.visitor)
        self.assertEqual(inactive.orders[1].miss_reason, MissReason.TIME_MISMATCH)
        self.assertEqual(declining.orders[1].miss_reason, MissReason.ALL_DECLINED)

    def test_passerby_forecast_excludes_future_arrivals(self) -> None:
        settings = replace(self.settings, visitor_order_minutes=0, extra_time_limit_minutes=6)
        request = replace(self.request, at=2)
        passer = Trip("passer", 2, "passerby", "path", "north")
        inputs = SimulationInputs((request,), (
            passer, replace(self.visitor, at=2.25), replace(self.visitor, id="later", at=2.5),
        ))
        control = simulate_errands(self.config, settings, inputs, include_passersby=False)
        with_passer = simulate_errands(self.config, settings, inputs, include_passersby=True)

        self.assertEqual(control.orders[0].miss_reason, MissReason.NO_CANDIDATE)
        (order,) = with_passer.orders
        self.assertEqual(order.courier, passer)
        self.assertEqual(order.predicted_additional_minutes, 6)
        self.assertEqual(order.purchased_at, 4)
        self.assertEqual(order.ready_at, 8.25)
        self.assertEqual(order.actual_additional_minutes(with_passer.end_minute), 8.25)

    def test_late_and_unfinished_are_distinct_and_deadline_is_inclusive(self) -> None:
        inputs = SimulationInputs((self.request,), (self.visitor,))
        for end, deadline, expected in ((30, 11, "late"), (30, 12, "on_time"), (11, 10, "unfinished")):
            with self.subTest(end=end, deadline=deadline):
                result = simulate_errands(
                    replace(self.config, end_minute=end), replace(self.settings, deadline_at_minute=deadline),
                    inputs, include_passersby=False,
                )
                self.assertEqual(result.orders[0].status_at(result.end_minute), expected)

    def test_report_reconciles_deadline_counts_for_visitors_only(self) -> None:
        period = TrafficPeriod(
            0, 15, 100, 100, 100,
            {"north": 1}, {"north": 1}, {"north": 1},
        )
        config = replace(self.config, periods=(period,), area_matching=AreaMatchingConfig(False))
        settings = replace(
            self.settings, deadline_at_minute=0, fees_yen=(250,),
            profiles=(DayProfile(),), peak_start_minute=0, peak_end_minute=15,
        )
        visitors, = run_study(config, settings, range(42, 45))["results"]

        self.assertFalse(visitors["include_passersby"])
        self.assertEqual(
            visitors["by_courier_kind"]["passerby"]["mean_participation_per_day"]["trips"], 0,
        )
        self.assertGreater(visitors["late"], 0)
        self.assertEqual(visitors["on_time_per_request"], 0)
        self.assertEqual(visitors["on_time_per_matched"], 0)
        self.assertEqual(visitors["requests"], visitors["matched"] + visitors["missed"])
        self.assertEqual(visitors["matched"], visitors["on_time"] + visitors["late"] + visitors["unfinished"])
        self.assertEqual(visitors["missed"], sum(visitors["missed_by_reason"].values()))
        self.assertEqual(visitors["missed"], sum(row["missed"] for row in visitors["by_15_minutes_and_destination"]))
        self.assertEqual(visitors["missed"], visitors["peak"]["missed"])
        self.assertEqual(visitors["peak"]["by_destination"]["north"]["missed"], visitors["missed"])

    def test_reward_can_change_acceptance_at_the_same_predicted_extra_time(self) -> None:
        settings = replace(
            self.settings, rewards_yen=(120, 150),
            acceptance_by_reward={
                "120": {"visitor": ((2, 1), (12, 0))},
                "150": {"visitor": ((2, 0), (12, 1))},
            },
        )
        inputs = SimulationInputs((self.request,), (self.visitor,))
        lower = simulate_errands(self.config, settings, inputs, include_passersby=False, reward_yen=120)
        higher = simulate_errands(self.config, settings, inputs, include_passersby=False, reward_yen=150)

        self.assertEqual(lower.orders[0].miss_reason, MissReason.ALL_DECLINED)
        self.assertEqual(higher.orders[0].predicted_additional_minutes, 2.5)

    def test_price_can_change_requests_with_ordinary_visit_counts_held_constant(self) -> None:
        period = TrafficPeriod(0, 15, 100, 100, 100, {"north": 1}, {"north": 1}, {"north": 1})
        config = replace(self.config, periods=(period,))
        settings = replace(self.settings, fees_yen=(250, 300), demand_by_fee={"300": 0})
        report = run_study(config, settings, range(42, 44))
        low, high = report["results"]

        self.assertGreater(low["requests"], 0)
        self.assertEqual(high["requests"], 0)
        self.assertEqual(high["visitor_wait_minutes"]["mean_paired_change"], 0)
        self.assertEqual(
            low["by_courier_kind"]["visitor"]["mean_participation_per_day"],
            high["by_courier_kind"]["visitor"]["mean_participation_per_day"],
        )

    def test_paid_maintenance_break_even_is_354_at_250_yen(self) -> None:
        self.assertEqual(self.finance(354)["break_even_monthly_completed"], 354)
        self.assertLess(self.finance(353)["monthly_balance_yen"], 0)
        self.assertGreaterEqual(self.finance(354)["monthly_balance_yen"], 0)

    def test_product_pass_through_increases_fees_without_increasing_revenue(self) -> None:
        separate = self.finance(354)
        bundled = self.finance(354, "including-product")
        self.assertEqual(separate["monthly_service_revenue_yen"], bundled["monthly_service_revenue_yen"])
        self.assertAlmostEqual(bundled["monthly_card_fees_yen"] - separate["monthly_card_fees_yen"], 354 * 21.6)
        self.assertGreater(bundled["break_even_monthly_completed"], 354)

    @staticmethod
    def finance(completed: int, settlement: str = "fee-only") -> dict:
        return monthly_finance(
            FinanceConfig(), projected_completed=Decimal(completed), fee=250, reward=150,
            payees=20, maintenance=20000, settlement=settlement,
        )
