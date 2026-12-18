"""Sylva's tests.

The engine tests run the real engine with a stand-in speech model, so they need no model files and no internet.
The browser tests in tests/ui drive the real pages in headless Chromium against the real engine.

Run with:
    python run_tests.py                      # everything
    python run_tests.py --quick              # leave out the slow tests and the browser tests
    pytest tests/test_storage.py -v          # one file
    pytest -m slow                           # only the slow tests
"""
