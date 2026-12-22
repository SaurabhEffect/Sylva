"""``python -m engine`` starts the engine (the desktop app runs it this way in development)."""

import sys

from engine.ipc_server import main

if __name__ == "__main__":
    sys.exit(main())
