"""Start the Yu-Gi-Oh! Collection server in this window.

    .venv\\Scripts\\python.exe run.py [--port 5680] [--data DIR] [--no-phone]

The page is then at http://127.0.0.1:5680/ (this PC only). Ctrl+C stops it.
To start it without a window and open the page, use launch.pyw instead.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ygocol import server  # noqa: E402

if __name__ == "__main__":
    sys.exit(server.main())
