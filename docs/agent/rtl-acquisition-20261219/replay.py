"""Offline size replay from the repository root. No subprocesses or online calls."""
import csv
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "r2g-skills/rtl-acquire/scripts"))
from common import acquire_filters as filters


def stats(rows, low, high):
    hits = [i for i, row in enumerate(rows, 1) if low <= row["cells"] <= high]
    return len(hits), sum(i <= 20 for i in hits), hits[9] if len(hits) >= 10 else None


def replay():
    with Path(__file__).with_name("nangate45_sizes.csv").open() as f:
        rows = [dict(rtl_loc=int(r["rtl_loc"]), cells=int(r["cells"])) for r in csv.DictReader(f)]
    print(f"{len(rows)} historical observations. Ranking sees only the RTL line count.")
    print("range | total hits | first 20 (shortest / priority) | rank of tenth hit (shortest / priority)")
    for low, high in [(10000, 200000), (10000, 50000), (1000, 20000), (2000, 10000)]:
        spec = filters.FilterSpec.from_dict({"min_cells": low, "max_cells": high})
        base = sorted(rows, key=lambda r: r["rtl_loc"])
        ranked = sorted(rows, key=lambda r: filters.priority(spec, {"rtl_loc": r["rtl_loc"]}))
        total, first, tenth = stats(base, low, high)
        _, new_first, new_tenth = stats(ranked, low, high)
        print(f"{low}..{high} | {total} | {first} / {new_first} | {tenth} / {new_tenth}")


if __name__ == "__main__":
    replay()
