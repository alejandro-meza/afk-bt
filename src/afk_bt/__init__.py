"""Carry the afk-bt scripts in a wheel and run the afk command."""

import os
import sys
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parent / "data"
    if not root.is_dir():  # editable install: use the checkout
        root = Path(__file__).resolve().parents[2]
    os.environ["AFK_PYTHON"] = sys.executable
    os.execvp("bash", ["bash", str(root / "bin" / "afk"), *sys.argv[1:]])
