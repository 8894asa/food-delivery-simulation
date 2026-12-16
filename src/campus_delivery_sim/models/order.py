"""配達需要と注文の割り当て状態。"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class DeliveryRequest:
    id: str
    at: float
    destination: str


@dataclass
class DeliveryOrder:
    id: str
    destination_area_id: str | None = None
    assigned_courier_id: str | None = field(default=None, init=False)
