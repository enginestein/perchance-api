#!/usr/bin/env python3
"""Run the terminal client from a source checkout."""

from __future__ import annotations

import sys

from perchance_chat_api.terminal import main

if __name__ == "__main__":
    sys.exit(main())
