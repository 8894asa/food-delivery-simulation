import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from campus_delivery_sim.analysis.output_paths import create_run_dir, latest_output


class OutputPathsTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.day = date(2026, 12, 23)

    def test_numbering_restarts_each_day_without_reusing_existing_outputs(self):
        first = create_run_dir(self.root, on=self.day)
        (first / "study.json").write_text("{}", encoding="utf-8")
        second = create_run_dir(self.root, on=self.day)
        next_day = create_run_dir(self.root, on=date(2026, 12, 24))
        self.assertEqual(first.relative_to(self.root).as_posix(), "2026-12-23/001")
        self.assertEqual(second.name, "002")
        self.assertEqual(next_day.name, "001")
        self.assertTrue((first / "study.json").is_file())

    def test_concurrent_runs_receive_distinct_numbers(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            destinations = list(pool.map(lambda _: create_run_dir(self.root, on=self.day), range(16)))
        self.assertEqual({p.name for p in destinations}, {f"{i:03}" for i in range(1, 17)})

    def test_latest_uses_matching_file_and_numeric_order(self):
        first = create_run_dir(self.root, on=self.day)
        for identifier in ("999", "1000"):
            run = first.parent / identifier
            run.mkdir()
            (run / "study.json").write_text("{}", encoding="utf-8")
        newer = create_run_dir(self.root, on=date(2026, 12, 24))
        (newer / "errand-study.json").write_text("{}", encoding="utf-8")
        self.assertEqual(latest_output("study.json", self.root).parent.name, "1000")
        self.assertEqual(latest_output("errand-study.json", self.root).parent, newer)

    def test_original_flat_and_archived_outputs_can_still_be_found(self):
        old = self.root / "legacy"
        old.mkdir()
        archived = old / "study.json"
        archived.write_text("{}", encoding="utf-8")
        self.assertEqual(latest_output("study.json", self.root), archived)
        flat = self.root / "study.json"
        flat.write_text("{}", encoding="utf-8")
        self.assertEqual(latest_output("study.json", self.root), flat)
        with self.assertRaises(FileNotFoundError):
            latest_output("missing.json", self.root)
