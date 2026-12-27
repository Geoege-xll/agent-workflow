"""Compatibility import for the original native adapter path."""
import sys
from lib.hosts import host_events
sys.modules[__name__] = host_events
