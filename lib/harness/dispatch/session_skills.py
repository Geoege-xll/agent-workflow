"""Compatibility imports for bound Skill selection and complete-read evidence."""
import sys
from lib.skills import bound_skills
sys.modules[__name__] = bound_skills
