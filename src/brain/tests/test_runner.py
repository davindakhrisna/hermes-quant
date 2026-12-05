import unittest

from runner import should_act


class RunnerTests(unittest.TestCase):
    def state(self, **overrides):
        base = {"halted": False, "live_workspace_id": 1, "open_positions": 0}
        base.update(overrides)
        return base

    def test_act_on_new_bar(self) -> None:
        self.assertTrue(should_act(self.state(), last_bar_ts=10, last_acted_ts=None, signal=1))

    def test_no_second_action_on_same_bar(self) -> None:
        self.assertFalse(should_act(self.state(), last_bar_ts=10, last_acted_ts=10, signal=1))

    def test_no_action_when_halted(self) -> None:
        self.assertFalse(should_act(self.state(halted=True), last_bar_ts=10, last_acted_ts=None, signal=1))

    def test_no_action_with_open_position(self) -> None:
        self.assertFalse(should_act(self.state(open_positions=1), last_bar_ts=10, last_acted_ts=None, signal=1))

    def test_no_action_without_live_workspace(self) -> None:
        self.assertFalse(should_act(self.state(live_workspace_id=0), last_bar_ts=10, last_acted_ts=None, signal=1))

    def test_no_action_without_signal(self) -> None:
        self.assertFalse(should_act(self.state(), last_bar_ts=10, last_acted_ts=None, signal=0))
