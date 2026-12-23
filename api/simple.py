"""Alias of api/go.py so the endpoint also answers at /api/simple."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from go import handler  # noqa: E402,F401
