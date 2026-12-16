"""1店舗の調理キュー。"""

from dataclasses import dataclass, field


@dataclass
class Kitchen:
    orders_per_hour: float
    available_at: float = field(default=0.0, init=False)

    def enqueue(self, ordered_at: float) -> float:
        """来店注文と配達注文を同じ先着順で調理し、調理完了時刻を返す。"""
        self.available_at = max(ordered_at, self.available_at) + 60 / self.orders_per_hour
        return self.available_at
