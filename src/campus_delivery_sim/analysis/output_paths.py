"""Locate run outputs grouped by local date and daily sequence number."""

from datetime import date
from pathlib import Path

OUTPUT_ROOT = Path("outputs")


def _run_folders(day: Path) -> list[Path]:
    return [entry for entry in day.iterdir() if entry.is_dir() and entry.name.isascii()
            and entry.name.isdecimal() and len(entry.name) >= 3]


def create_run_dir(root: Path = OUTPUT_ROOT, *, on: date | None = None) -> Path:
    day = root / (on or date.today()).isoformat()
    day.mkdir(parents=True, exist_ok=True)
    number = max((int(entry.name) for entry in _run_folders(day)), default=0) + 1
    while True:
        run = day / f"{number:03d}"
        try:
            run.mkdir()
        except FileExistsError:
            number += 1
        else:
            return run


def latest_output(filename: str, root: Path = OUTPUT_ROOT) -> Path:
    if root.is_dir():
        for day in sorted(root.iterdir(), reverse=True):
            try:
                valid_date = date.fromisoformat(day.name).isoformat() == day.name
            except ValueError:
                continue
            if not valid_date or not day.is_dir():
                continue
            for run in sorted(_run_folders(day), key=lambda entry: int(entry.name), reverse=True):
                candidate = run / filename
                if candidate.is_file():
                    return candidate
    for folder in (root, root / "legacy"):
        candidate = folder / filename
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"{filename} が {root} にありません。先に対応する分析を実行してください。")
