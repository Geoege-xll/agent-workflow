"""Compatibility imports for the original controlled-document decision entry."""
import sys
from lib.documents import document_projection
sys.modules[__name__] = document_projection
