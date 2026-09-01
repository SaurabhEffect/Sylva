"""Sylva comprehensive test suite.

Covers Phase 1-4 regression, Phase 5 edge cases, performance, and hardening.

Run with:
    pytest tests/ -v
    pytest tests/ -v -m "not slow"  # Skip slow tests
    pytest tests/test_comprehensive.py::TestPhase4Storage -v  # Specific class
"""
