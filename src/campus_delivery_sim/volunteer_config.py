"""自由参加型配達の設定。既存の売上資料と費用設定を再利用する。"""

import tomllib
from dataclasses import dataclass
from pathlib import Path

from .errand_config import FinanceConfig, load_errand_config


@dataclass(frozen=True)
class Condition:
    name: str
    ordinary_lunch: float
    delivery_lunch: float
    orders_per_hour: float
    parallel: int
    duration_cv: float
    registered: int | None
    fee: int
    reward: int
    max_batch: int
    batch_wait: float
    extra: float
    cook: str
    admission: str
    rejoin: float
    max_trips: int
    destinations: tuple[str, ...]
    availability_scale: float = 1
    acceptance_scale: float = 1
    response_scale: float = 1
    inbound_scale: float = 1
    walk_scale: float = 1
    alternative_profile: bool = False
    migration: bool = False
    fixed_demand: bool = False
    lunch_only: bool = False


@dataclass(frozen=True)
class Settings:
    service: dict
    demand: dict
    routes: dict
    supply: dict
    criteria: dict
    finance: FinanceConfig
    maintenance: float
    product_values: tuple[int, ...]
    study: dict
    base: Condition

    @property
    def slots(self) -> int:
        return self.service["observe_until"] // 30

    def walk(self, origin: str, destination: str, condition: Condition) -> float:
        return 0.0 if origin == destination else self.routes[origin][destination] * condition.walk_scale


def load_settings(path: Path) -> Settings:
    with path.open("rb") as file:
        data = tomllib.load(file)
    service, demand, routes, supply = (data[key] for key in ("service", "demand", "routes", "supply"))
    kitchen, operation, finance = (data[key] for key in ("kitchen", "operation", "finance"))
    destinations = tuple(demand["destination_weights"])
    locations = ("store", *destinations)
    for origin in locations:
        for destination in locations:
            if origin != destination and routes.get(origin, {}).get(destination, -1) < 0:
                raise ValueError(f"徒歩経路が未設定です: {origin} → {destination}")
    end = service["observe_until"]
    if not (0 <= service["lunch_start"] < service["lunch_end"] <= service["ordering_end"] < end):
        raise ValueError("昼・受付終了・観測終了の順序を確認してください")
    if any(service[key] % 30 for key in ("lunch_start", "lunch_end", "ordering_end", "observe_until")):
        raise ValueError("昼・受付終了・観測終了は30分刻みで指定してください")
    if not 0 < service["target"] <= service["deadline"]:
        raise ValueError("目標・許容時間を確認してください")
    if len(supply["availability"]) < end // 30 or any(not 0 <= x <= 1 for x in supply["availability"]):
        raise ValueError("30分枠ごとの稼働可能率を指定してください")
    if set(supply["origin_weights"]) - {"near_store", *locations}:
        raise ValueError("配達員の初期所在地が不明です")
    if supply["retry_minutes"] <= 0 or supply["max_offer_wait"] < 0:
        raise ValueError("依頼再通知の時間設定を確認してください")
    for key in ("near_store_minutes", "response_minutes"):
        low, high = supply[key]
        if not 0 <= low <= high:
            raise ValueError(f"{key} の範囲を確認してください")
    base = Condition(
        name="standard", ordinary_lunch=demand["ordinary_lunch"], delivery_lunch=demand["delivery_lunch"],
        **kitchen, **operation, rejoin=supply["rejoin"], max_trips=supply["max_trips"], destinations=destinations,
    )
    fees = load_errand_config(path.parent / finance["source"]).finance
    return Settings(service, demand, routes, supply, data["criteria"], fees, finance["maintenance"],
                    tuple(finance["product_values"]), data["study"], base)
