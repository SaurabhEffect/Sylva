#!/usr/bin/env python3
"""Test runner and reporter for Sylva test suite.

Usage:
    python run_tests.py              # Run all tests
    python run_tests.py --quick      # Skip slow tests
    python run_tests.py --coverage   # With coverage report
    python run_tests.py --performance  # Performance tests only
"""

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent
ENGINE_DIR = ROOT / "engine"


def run_tests(
    quick: bool = False,
    coverage: bool = False,
    performance: bool = False,
    verbose: bool = True,
):
    """Run pytest with specified options."""
    cmd = [sys.executable, "-m", "pytest", "tests/"]

    if verbose:
        cmd.append("-v")

    if quick:
        cmd.extend(["-m", "not slow"])
        print("🏃 Quick mode (skipping slow tests)...")
    elif performance:
        cmd.extend(["-m", "performance"])
        print("📊 Performance tests only...")
    else:
        print("🧪 Running full test suite...")

    if coverage:
        cmd.extend(["--cov=engine", "--cov-report=html"])
        print("📈 Coverage report enabled...")

    # Show test summary
    cmd.append("--tb=short")

    print(f"\n{'='*60}")
    print(f"Running: {' '.join(cmd)}")
    print(f"{'='*60}\n")

    # Run tests
    result = subprocess.run(cmd, cwd=ROOT, capture_output=False)
    return result.returncode


def main():
    parser = argparse.ArgumentParser(
        description="Sylva test runner and reporter"
    )
    parser.add_argument(
        "--quick",
        action="store_true",
        help="Skip slow tests",
    )
    parser.add_argument(
        "--coverage",
        action="store_true",
        help="Generate coverage report",
    )
    parser.add_argument(
        "--performance",
        action="store_true",
        help="Run performance tests only",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Minimal output",
    )

    args = parser.parse_args()

    # Run tests
    exit_code = run_tests(
        quick=args.quick,
        coverage=args.coverage,
        performance=args.performance,
        verbose=not args.quiet,
    )

    if exit_code == 0:
        print(f"\n{'='*60}")
        print("✅ All tests passed!")
        print(f"{'='*60}")
    else:
        print(f"\n{'='*60}")
        print("❌ Some tests failed!")
        print(f"{'='*60}")

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
