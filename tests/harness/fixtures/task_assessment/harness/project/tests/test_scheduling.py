from unittest import TestCase

from engine.scheduling import ready


class Scheduling(TestCase):
    def test_waits_for_input(self):
        tasks = {"produce": set(), "consume": {"produce"}}
        self.assertEqual(["produce"], ready(tasks, set()))
        self.assertEqual(["consume"], ready(tasks, {"produce"}))
