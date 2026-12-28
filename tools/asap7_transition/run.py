"""Replay the 2026-12-28 source-held-out diagnostic without EDA or model calls.

From experiments/runtime in a trusted archive workspace, run
    python -B tools/asap7_transition/run.py ../checks/transition-replay

Requires NumPy and the original margin and ranking runs, their checks,
asap7-risk-20261228/diagnostic and the independently audited
asap7-transition-20261228/truth/s_regressions.csv. These inputs are not
part of the source release. No output directory may be reused.
"""
import argparse
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory under experiments/checks")
    dest = parser.parse_args().output.resolve()
    checks = (Path(__file__).resolve().parents[3] / "checks").resolve()
    if not dest.is_relative_to(checks) or dest == checks or dest.exists():
        parser.error("choose a new directory under experiments/checks")

    # The standalone readers share a single output directory and one pinned
    # version of the measurement code, separate from the live repair runtime.
    dest.mkdir(mode=0o700)
    os.chdir(dest)
    import extract
    import responses
    import envelope
    import checks as audit
    import plot

    for stage in (extract, responses, envelope, audit, plot):
        stage.run()
    print(dest)


if __name__ == "__main__":
    main()
