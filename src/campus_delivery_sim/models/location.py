"""学内の地点と徒歩経路。"""

from dataclasses import dataclass, field
from math import inf, isfinite


@dataclass(frozen=True)
class CampusMap:
    areas: dict[str, str | None]
    links: tuple[tuple[str, str, float], ...]
    _walking_times: dict[str, dict[str, float]] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        times = {
            origin: {destination: 0.0 if origin == destination else inf for destination in self.areas}
            for origin in self.areas
        }
        for origin, destination, minutes in self.links:
            if origin not in times or destination not in times or not isfinite(minutes) or minutes <= 0:
                raise ValueError(f"徒歩経路には登録済みの地点と正の所要時間が必要です: {origin}, {destination}")
            times[origin][destination] = times[destination][origin] = min(times[origin][destination], minutes)

        for via in times:
            for origin in times:
                for destination in times:
                    times[origin][destination] = min(
                        times[origin][destination], times[origin][via] + times[via][destination]
                    )
        if any(minutes == inf for row in times.values() for minutes in row.values()):
            raise ValueError("徒歩経路ですべての地点を接続してください")
        object.__setattr__(self, "_walking_times", times)

    def walk(self, origin: str, destination: str) -> float:
        return self._walking_times[origin][destination]
