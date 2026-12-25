"""Production grammar must preserve lexical polarity and operation scope."""

import pytest

from backend.services.mission_composition.interpretation.entrypoint import _generated_qualification_matches


@pytest.mark.parametrize(
    "fragment,excluded,expected",
    [
        ("qualify prospects", False, True),
        ("do not qualify prospects", True, True),
        ("qualify prospects", True, False),
        ("do not qualify prospects", False, False),
        ("qualify prospects; send messages", False, False),
        ("do not qualify prospects; send messages", True, False),
        ("", False, False),
    ],
)
def test_generated_qualification_scope(fragment, excluded, expected):
    assert _generated_qualification_matches(fragment, excluded=excluded) is expected
