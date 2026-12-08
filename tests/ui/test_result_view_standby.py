from dataclasses import replace

import pytest

from ClipAI.core.models import PopupBounds
from ClipAI.core.ports import RuntimeActivity
from ClipAI.ui.result_view_standby import ResultViewStandby, StandbyBuild, StandbyUiState
from ClipAI.ui.result_dialog import ResultDialogPresenter


class Harness:
    def __init__(self, *, enabled=True, with_activity=True):
        self.now = 0.0
        self.activity = RuntimeActivity(0, 0, 0, False)
        self.ui = StandbyUiState(1, PopupBounds(10, 20, 400, 320), False, False)
        self.events = []
        self.alive = True
        self.view = object()
        self.steps = (lambda: self.events.append("widgets"), lambda: self.events.append("layout"))
        self.owner = ResultViewStandby(
            enabled=enabled, activity=self if with_activity else None,
            read_ui=lambda: self.ui, start_build=self.start, clock=lambda: self.now,
        )

    def current(self):
        return self.activity

    def start(self, bounds):
        self.events.append(("host", bounds))
        return StandbyBuild(self.view, self.steps, lambda: self.alive, lambda: self.events.append("close"))

    def ready(self):
        self.now = 1.0
        for _ in range(3):
            self.owner.tick()


def test_visible_result_blocks_host_but_does_not_block_existing_widget_steps():
    test = Harness()
    test.now = 1
    test.ui = replace(test.ui, result_visible=True)
    test.owner.tick()
    assert not test.events
    test.ui = replace(test.ui, result_visible=False)
    test.owner.tick()
    assert test.events == [("host", test.ui.bounds)]
    assert test.owner.take().outcome == "building"
    test.ui = replace(test.ui, result_visible=True)
    test.owner.tick()
    assert test.events == [("host", test.ui.bounds), "widgets"]
    test.owner.tick()
    assert test.events[-1] == "layout"
    assert test.owner.take().view is test.view
    assert test.owner.take().outcome == "miss"


def test_input_and_owned_surfaces_pause_refill_at_each_step():
    test = Harness()
    test.now = 1
    test.owner.tick()
    test.activity = RuntimeActivity(1, 1.1, 1.1, True)
    test.now = 5
    test.owner.tick()
    test.activity = RuntimeActivity(0, 1.1, 5, False)
    test.owner.tick()
    assert test.events == [("host", test.ui.bounds)]
    test.ui = replace(test.ui, owned_surface_open=True)
    test.now = 6
    test.owner.tick()
    assert test.events == [("host", test.ui.bounds)]
    test.ui = replace(test.ui, owned_surface_open=False)
    test.owner.tick()
    assert test.events[-1] == "widgets"


def test_take_preserves_ineligible_slot_then_uses_scale_only():
    test = Harness()
    test.ready()
    test.ui = replace(test.ui, owned_surface_open=True, scale=1.5)
    assert test.owner.take().outcome == "ineligible"
    test.ui = replace(test.ui, owned_surface_open=False, scale=1, bounds=PopupBounds(-1920, 20, 410, 300))
    assert test.owner.take().outcome == "hit"
    assert "close" not in test.events


@pytest.mark.parametrize("alive,scale", [(False, 1), (True, 1.5)])
def test_invalid_take_closes_the_candidate_once(alive, scale):
    test = Harness()
    test.ready()
    test.alive = alive
    test.ui = replace(test.ui, scale=scale)
    assert test.owner.take().outcome == "invalidated"
    test.owner.close()
    assert test.events.count("close") == 1


def test_failed_widget_step_releases_partial_host():
    test = Harness()

    def fail():
        raise RuntimeError("fixture")

    test.steps = (fail,)
    test.now = 1
    test.owner.tick()
    test.owner.tick()
    assert test.events == [("host", test.ui.bounds), "close"]
    assert test.owner.take().outcome == "miss"


@pytest.mark.parametrize("enabled,with_activity", [(False, True), (True, False)])
def test_disabled_standby_never_constructs_or_takes(enabled, with_activity):
    test = Harness(enabled=enabled, with_activity=with_activity)
    test.ready()
    assert test.owner.take().outcome == "disabled"
    assert test.events == []


def test_tick_projects_accepted_commands_before_refill():
    class Root:
        def after(self, _delay, callback):
            self.callback = callback
            return "tick"

        def mainloop(self):
            self.callback()

    presenter = ResultDialogPresenter.__new__(ResultDialogPresenter)
    presenter._root = Root()
    presenter._stopping = False
    presenter._destroy_root = lambda: None
    presenter._quit_mainloop = lambda: None
    events = []
    presenter._drain_updates = lambda: events.append("snapshots")
    presenter._standby = type("Standby", (), {"tick": lambda _self: events.append("refill")})()

    presenter.run(lambda: events.append("commands"))

    assert events == ["commands", "snapshots", "refill"]
