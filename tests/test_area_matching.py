from random import Random
from unittest import TestCase

from campus_delivery_sim.config import AreaMatchingConfig
from campus_delivery_sim.models.courier import Courier
from campus_delivery_sim.models.order import DeliveryOrder
from campus_delivery_sim.simulation.arrivals import create_courier
from campus_delivery_sim.simulation.engine import handle_delivery_order_arrival


class AreaMatchingTest(TestCase):
    def test_matches_same_area_at_order_arrival(self):
        order = DeliveryOrder("order-1", "north")
        different_area = Courier("courier-1", "south")
        same_area = Courier("courier-2", "north")

        assigned = handle_delivery_order_arrival(
            order, [different_area, same_area], AreaMatchingConfig()
        )

        self.assertIs(assigned, same_area)
        self.assertEqual(order.assigned_courier_id, same_area.id)
        self.assertEqual(same_area.assigned_order_id, order.id)
        self.assertIsNone(different_area.assigned_order_id)

    def test_leaves_order_unassigned_without_a_matching_area(self):
        for destination_area_id, home_area_id in [("north", "south"), (None, None)]:
            with self.subTest(destination=destination_area_id, home=home_area_id):
                order = DeliveryOrder("order-1", destination_area_id)
                courier = Courier("courier-1", home_area_id)

                assigned = handle_delivery_order_arrival(order, [courier], AreaMatchingConfig())

                self.assertIsNone(assigned)
                self.assertIsNone(order.assigned_courier_id)
                self.assertIsNone(courier.assigned_order_id)

    def test_samples_cross_area_permission_when_the_courier_joins(self):
        config = AreaMatchingConfig(cross_area_courier_rate=0.2)
        rng = Random(1)
        cross_area = create_courier("courier-1", "south", config, rng)
        local_only = create_courier("courier-2", "south", config, rng)
        order = DeliveryOrder("order-1", "north")

        self.assertTrue(cross_area.can_cross_areas)
        self.assertFalse(local_only.can_cross_areas)
        self.assertIsNone(handle_delivery_order_arrival(order, [local_only], config))
        self.assertIs(handle_delivery_order_arrival(order, [cross_area], config), cross_area)

    def test_disabled_area_matching_accepts_different_or_missing_areas(self):
        config = AreaMatchingConfig(enforce_area_match=False)
        for destination_area_id, home_area_id in [("north", "south"), (None, None)]:
            with self.subTest(destination=destination_area_id, home=home_area_id):
                order = DeliveryOrder("order-1", destination_area_id)
                courier = Courier("courier-1", home_area_id)

                self.assertIs(handle_delivery_order_arrival(order, [courier], config), courier)

    def test_reserves_one_order_per_courier_even_without_area_matching(self):
        config = AreaMatchingConfig(enforce_area_match=False)
        first_order = DeliveryOrder("order-1")
        second_order = DeliveryOrder("order-2")
        first_courier = Courier("courier-1")
        second_courier = Courier("courier-2")

        self.assertIs(
            handle_delivery_order_arrival(first_order, [first_courier], config), first_courier
        )
        self.assertIsNone(handle_delivery_order_arrival(first_order, [second_courier], config))
        self.assertIsNone(handle_delivery_order_arrival(second_order, [first_courier], config))
        self.assertIs(
            handle_delivery_order_arrival(second_order, [first_courier, second_courier], config),
            second_courier,
        )
        self.assertEqual(first_order.assigned_courier_id, first_courier.id)
        self.assertEqual(first_courier.assigned_order_id, first_order.id)
