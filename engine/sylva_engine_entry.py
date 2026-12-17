"""Start-up file of the bundled engine (PyInstaller runs this one; developers run ``python -m engine``)."""

import multiprocessing
import sys


def run() -> int:
    multiprocessing.freeze_support()  # harmless everywhere; required on Windows if anything ever starts a process
    from engine.ipc_server import main

    return int(main() or 0)


if __name__ == "__main__":
    sys.exit(run())
