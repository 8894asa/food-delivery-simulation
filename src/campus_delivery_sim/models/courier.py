"""学内を移動する人と配達の割り当て状態。"""

from dataclasses import dataclass, field
from typing import Literal

TripKind = Literal["visitor", "passerby"]


@dataclass(frozen=True)
class Trip:
    id: str
    at: float
    kind: TripKind
    current_location: str
    destination: str
    home_area_id: str | None = None


@dataclass
class Courier:
    id: str
    home_area_id: str | None = None
    can_cross_areas: bool = False
    assigned_order_id: str | None = field(default=None, init=False)
