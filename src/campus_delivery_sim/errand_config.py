"""おつかいの参加条件、感度分析、月間費用の設定。"""

import tomllib
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path


def nonnegative(value: float) -> bool:
    return isfinite(value) and value >= 0


def probability(value: float) -> bool:
    return 0 <= value <= 1


@dataclass(frozen=True)
class Participation:
    willingness: float = 0.5
    availability: float = 0.7
    acceptance: float = 0.5
    available_from: float = 0
    available_until: float | None = None


@dataclass(frozen=True)
class DayProfile:
    name: str = "standard"
    willingness_multiplier: float = 1
    availability_multiplier: float = 1
    demand_multiplier: float = 1
    period_demand_multipliers: tuple[float, ...] = ()


@dataclass(frozen=True)
class FinanceConfig:
    product_yen: float = 600
    business_days: int = 20
    card_rate: float = 0.036
    monthly_payees: tuple[int, ...] = (20,)
    monthly_yen_per_payee: float = 200
    payout_fixed_yen: float = 250
    payout_rate: float = 0.0025
    server_yen: float = 3000
    maintenance_yen: tuple[float, ...] = (0, 20000)
    settlements: tuple[str, ...] = ("fee-only", "including-product")

    def __post_init__(self) -> None:
        if type(self.business_days) is not int or self.business_days <= 0:
            raise ValueError("business_days は正の整数にしてください")
        if not self.monthly_payees or any(type(n) is not int or n < 1 for n in self.monthly_payees):
            raise ValueError("monthly_payees に正の整数を指定してください")
        costs = (self.product_yen, self.monthly_yen_per_payee, self.payout_fixed_yen,
                 self.server_yen, *self.maintenance_yen)
        if not self.maintenance_yen or not all(map(nonnegative, costs)):
            raise ValueError("費用には有限の0以上の値を指定してください")
        if not all(map(probability, (self.card_rate, self.payout_rate))):
            raise ValueError("決済・振込料率は0以上1以下にしてください")
        if not self.settlements or set(self.settlements) - {"fee-only", "including-product"}:
            raise ValueError("決済方式は fee-only または including-product を指定してください")


@dataclass(frozen=True)
class ErrandConfig:
    store_name: str = "学内バーガー店（バーガーキングを想定した仮想店舗）"
    visitor: Participation = field(default_factory=Participation)
    passerby: Participation = field(default_factory=lambda: Participation(0.35, 0.6))
    visitor_order_minutes: float = 4
    passerby_contact_minutes: float = 2
    passerby_order_minutes: float = 1
    extra_time_limit_minutes: float = 12
    deadline_after_request_minutes: float = 15
    deadline_at_minute: float | None = None
    peak_start_minute: float = 60
    peak_end_minute: float = 120
    fees_yen: tuple[int, ...] = (200, 250, 300)
    rewards_yen: tuple[int, ...] = (150,)
    demand_by_fee: dict[str, float] = field(default_factory=dict)
    acceptance_by_reward: dict[str, dict[str, tuple[tuple[float, float], ...]]] = field(default_factory=dict)
    profiles: tuple[DayProfile, ...] = (DayProfile(),)
    finance: FinanceConfig = field(default_factory=FinanceConfig)

    def __post_init__(self) -> None:
        minutes = (self.visitor_order_minutes, self.passerby_contact_minutes,
                   self.passerby_order_minutes, self.extra_time_limit_minutes,
                   self.deadline_after_request_minutes, self.peak_start_minute, self.peak_end_minute)
        if not all(map(nonnegative, minutes)) or self.peak_start_minute >= self.peak_end_minute:
            raise ValueError("時間は有限の0以上とし、ピーク開始を終了より前にしてください")
        if self.deadline_at_minute is not None and not nonnegative(self.deadline_at_minute):
            raise ValueError("deadline_at_minute は有限の0以上にしてください")
        for participant in (self.visitor, self.passerby):
            if not all(map(probability, (participant.willingness, participant.availability, participant.acceptance))):
                raise ValueError("参加意思・稼働可能率・承諾率は0以上1以下にしてください")
            if not nonnegative(participant.available_from) or (
                participant.available_until is not None and (
                    not nonnegative(participant.available_until)
                    or participant.available_until < participant.available_from
                )
            ):
                raise ValueError("稼働可能時間帯を確認してください")
        for prices in (self.fees_yen, self.rewards_yen):
            if not prices or any(type(price) is not int or price < 0 for price in prices):
                raise ValueError("料金・報酬には0以上の整数を指定してください")
            if len(set(prices)) != len(prices):
                raise ValueError("料金・報酬の試験値が重複しています")
        if set(self.demand_by_fee) - {str(fee) for fee in self.fees_yen} or not all(
            map(nonnegative, self.demand_by_fee.values())
        ):
            raise ValueError("料金別需要のキーと倍率を確認してください")
        if set(self.acceptance_by_reward) - {str(reward) for reward in self.rewards_yen}:
            raise ValueError("報酬別承諾率には rewards_yen に含まれる報酬を指定してください")
        for by_kind in self.acceptance_by_reward.values():
            if set(by_kind) - {"visitor", "passerby"}:
                raise ValueError("報酬別承諾率の区分は visitor または passerby を指定してください")
            for bands in by_kind.values():
                previous = -1.0
                for upper, rate in bands:
                    if not nonnegative(upper) or upper <= previous or not probability(rate):
                        raise ValueError("追加時間の上限を昇順、承諾率を0以上1以下にしてください")
                    previous = upper
                if previous < self.extra_time_limit_minutes:
                    raise ValueError("承諾率の最後の帯は許容追加時間まで網羅してください")
        if not self.profiles or len({p.name for p in self.profiles}) != len(self.profiles):
            raise ValueError("日条件には重複のない名前を指定してください")
        for profile in self.profiles:
            if not all(map(nonnegative, (profile.willingness_multiplier, profile.availability_multiplier,
                                         profile.demand_multiplier, *profile.period_demand_multipliers))):
                raise ValueError("日条件の倍率は有限の0以上にしてください")

    def acceptance_at(self, reward_yen: int, kind: str, additional_minutes: float) -> float:
        bands = self.acceptance_by_reward.get(str(reward_yen), {}).get(kind)
        if bands is None:
            return getattr(self, kind).acceptance
        return next(rate for upper, rate in bands if additional_minutes <= upper)


def load_errand_config(path: Path) -> ErrandConfig:
    with path.open("rb") as source:
        settings = tomllib.load(source)
    for key, constructor in (
        ("visitor", Participation), ("passerby", Participation), ("finance", FinanceConfig),
    ):
        if key in settings:
            settings[key] = constructor(**settings[key])
    if "profiles" in settings:
        settings["profiles"] = tuple(DayProfile(**profile) for profile in settings["profiles"])
    return ErrandConfig(**settings)
