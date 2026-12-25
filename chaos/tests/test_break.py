import importlib.util
from pathlib import Path

import pytest

CHAOS = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("chaos_break", CHAOS / "break.py")
chaos = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chaos)

ACTIONS = ["traffic", "slow-v2", "v2-errors", "redis-down", "fix"]


@pytest.mark.parametrize("action", ACTIONS)
def test_only_this_project_is_touched(action):
    for command in chaos.commands(action, override="x.json"):
        assert command[:4] == ["docker", "compose", "-p", "bug-or-breach"]


def test_nothing_deletes_data():
    for action in ACTIONS:
        for command in chaos.commands(action, override="x.json"):
            assert not {"down", "rm", "-v", "--volumes", "kill", "prune"} & set(command)


def test_unknown_actions_are_refused():
    with pytest.raises(ValueError):
        chaos.commands("oneapp-down")


def test_the_agent_cannot_see_the_name_of_the_fault():
    """The settings end up in the container, so they must not say what is wrong."""
    for fault, module in chaos.BAD_RELEASES.items():
        settings = str(chaos.release_override(module)).replace(CHAOS.as_posix(), "").lower()
        assert not any(word in settings for word in ("slow", "error", "fault", "chaos", "bad", "broken"))


def test_every_bad_release_exists():
    for module in chaos.BAD_RELEASES.values():
        assert (CHAOS / "releases" / f"{module}.py").exists()
