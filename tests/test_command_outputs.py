"""Every command still shows its frozen output and touches the same files."""

import json
from pathlib import Path

import pytest

from tests.command_outputs import REFERENCE, SITUATIONS, outputs


# Paths, file identities and limits of the operating system are in the outputs.
pytestmark = pytest.mark.posix_only


@pytest.mark.parametrize("situation", SITUATIONS)
def test_commands_show_their_frozen_output(situation: str, tmp_path: Path) -> None:
    expected = json.loads(REFERENCE.read_text(encoding="utf-8"))
    assert set(expected) == set(SITUATIONS)

    actual = outputs(situation, tmp_path)

    # One command at a time, so that a difference names its command.
    for shown, frozen in zip(actual, expected[situation], strict=True):
        assert shown == frozen
