"""シミュレーション条件とTOMLシナリオの読み込み。"""

import tomllib
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path

from .models.location import CampusMap

DEFAULT_COOKING_ORDERS_PER_HOUR = 30


@dataclass(frozen=True)
class AreaMatchingConfig:
    enforce_area_match: bool = True
    cross_area_courier_rate: float = 0.0

    def __post_init__(self) -> None:
        if not 0.0 <= self.cross_area_courier_rate <= 1.0:
            raise ValueError("エリアを越えられる配達者の割合は0以上1以下にしてください")


@dataclass(frozen=True)
class TrafficPeriod:
    start_minute: float
    end_minute: float
    delivery_orders_per_hour: float = 0
    visitors_per_hour: float = 0
    passersby_per_hour: float = 0
    delivery_destinations: dict[str, float] = field(default_factory=dict)
    visitor_destinations: dict[str, float] = field(default_factory=dict)
    passerby_destinations: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class SimulationConfig:
    campus: CampusMap
    store_location: str
    passage_location: str
    end_minute: float
    periods: tuple[TrafficPeriod, ...] = ()
    cooking_orders_per_hour: float = DEFAULT_COOKING_ORDERS_PER_HOUR
    extra_time_limit_minutes: float = 5.0
    acceptance_probability: float = 0.5
    pickup_minutes: float = 0.5
    dropoff_minutes: float = 0.5
    baseline_participation_probability: float = 0.5
    baseline_delivery_minutes: float = 7.5
    area_matching: AreaMatchingConfig = field(default_factory=AreaMatchingConfig)

    def __post_init__(self) -> None:
        for name in ("store_location", "passage_location"):
            if getattr(self, name) not in self.campus.areas:
                raise ValueError(f"{name} に登録済みの地点を指定してください")
        for name in ("end_minute", "cooking_orders_per_hour"):
            value = getattr(self, name)
            if not isfinite(value) or value <= 0:
                raise ValueError(f"{name} は正の値にしてください")
        for name in ("extra_time_limit_minutes", "pickup_minutes", "dropoff_minutes", "baseline_delivery_minutes"):
            value = getattr(self, name)
            if not isfinite(value) or value < 0:
                raise ValueError(f"{name} は0以上にしてください")
        for name in ("acceptance_probability", "baseline_participation_probability"):
            if not 0 <= getattr(self, name) <= 1:
                raise ValueError(f"{name} は0以上1以下にしてください")
        self._validate_periods()

    def _validate_periods(self) -> None:
        previous_end = 0.0
        for period in self.periods:
            if not previous_end <= period.start_minute < period.end_minute <= self.end_minute:
                raise ValueError("時間帯は観測期間内で時系列順に並べ、重複を避けてください")
            previous_end = period.end_minute
            for rate, weights in (
                (period.delivery_orders_per_hour, period.delivery_destinations),
                (period.visitors_per_hour, period.visitor_destinations),
                (period.passersby_per_hour, period.passerby_destinations),
            ):
                if not isfinite(rate) or rate < 0:
                    raise ValueError("1時間あたりの発生数は0以上にしてください")
                if any(location not in self.campus.areas for location in weights):
                    raise ValueError("行き先の分布には登録済みの地点を指定してください")
                if any(not isfinite(weight) or weight < 0 for weight in weights.values()):
                    raise ValueError("行き先の重みは有限の0以上の値にしてください")
                total = sum(weights.values())
                if not isfinite(total) or (rate > 0 and total <= 0):
                    raise ValueError("発生数が正の時間帯には正の重みを持つ行き先が必要です")


def load_scenario(path: Path) -> SimulationConfig:
    with path.open("rb") as source:
        settings = tomllib.load(source)
    campus = settings.pop("campus")
    return SimulationConfig(
        campus=CampusMap(areas=campus["areas"], links=tuple(tuple(link) for link in campus["links"])),
        periods=tuple(TrafficPeriod(**period) for period in settings.pop("periods", [])),
        area_matching=AreaMatchingConfig(**settings.pop("area_matching", {})),
        **settings,
    )
