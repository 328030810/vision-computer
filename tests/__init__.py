"""Vision Computer test suite (Phase 2).

The NullHandler keeps expected WARNING records (timeout/cancellation tests)
from falling through to logging's ``lastResort`` stderr handler.  Tests that
assert logging use ``assertLogs`` on the specific child logger, which is
unaffected.
"""
import logging

logging.getLogger("vision_computer").addHandler(logging.NullHandler())
