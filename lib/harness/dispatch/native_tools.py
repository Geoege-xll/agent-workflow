"""Compatibility import for the original native adapter path."""
import sys
from lib.hosts import native_tools
sys.modules[__name__] = native_tools
