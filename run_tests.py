#!/usr/bin/env python3
"""Run Sylva's tests.

    python run_tests.py              # everything that can run on this computer
    python run_tests.py --quick      # leave out the slow tests and the browser tests
    python run_tests.py --ui         # only the browser tests of the front end (needs Playwright and Chromium)
    python run_tests.py --coverage   # also measure how much of the engine the tests run (htmlcov/index.html)

Anything else is passed on to pytest, for example:  python run_tests.py -k search -x
The Rust side has its own tests:  cd src-tauri && cargo test
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Sylva's tests.", epilog="Other arguments go to pytest.")
    parser.add_argument("--quick", action="store_true", help="skip the slow tests and the browser tests")
    parser.add_argument("--ui", action="store_true", help="only the browser tests")
    parser.add_argument("--coverage", action="store_true", help="measure test coverage of the engine")
    args, extra = parser.parse_known_args(argv)

    command = [sys.executable, "-m", "pytest", "--tb=short"]
    if args.ui:
        command += ["-m", "ui"]
    elif args.quick:
        command += ["-m", "not slow and not ui"]
    if args.coverage:
        command += ["--cov=engine", "--cov-report=term-missing:skip-covered", "--cov-report=html"]
    command += extra
    print("$ " + " ".join(command), flush=True)
    return subprocess.run(command, cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
