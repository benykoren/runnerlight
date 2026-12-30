"""Starts Runnerlight from its own folder, never from whatever folder the shell happens to be in."""
import sys

from runnerlight.__main__ import main

sys.exit(main())
