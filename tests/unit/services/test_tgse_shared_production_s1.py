from backend.services.mission_composition.interpretation import entrypoint
from backend.services.mission_composition.interpretation.normalize import normalize_instruction_text


def test_same_spelling_owner_for_generated_language():
    assert (
        entrypoint._generated_language("reseach propects") == normalize_instruction_text("reseach propects").normalized
    )


def test_generated_layout_preserved():
    assert entrypoint._generated_language("  reseach\npropects  ") == "  research\nprospects  "


def test_generated_language_uses_existing_owner(monkeypatch):
    calls = []

    def spy(fragment):
        calls.append(fragment)
        return fragment, [], []

    monkeypatch.setattr(entrypoint, "apply_spelling_candidates", spy)
    assert entrypoint._generated_language("Research ") == "Research "
    assert calls == ["Research "]
