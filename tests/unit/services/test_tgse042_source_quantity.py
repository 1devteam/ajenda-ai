import pytest

from backend.services.mission_composition.intent_interpreter import _source_count_observation, interpret_instruction
from backend.services.mission_intake_quality import _has_scope_signal


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Inspect 1 stored company", ("1", None)),
        ("Review one archived company", ("one", None)),
        ("Retrieve six existing companies", ("six", None)),
        ("Review one account", ("one", None)),
        ("Inspect up to one company", ("one", "up to")),
        ("Read between one and two companies", ("one and two", "between")),
        ("Review existing companies from January 2026", None),
        ("Review company ACME 123", None),
        ("Review one existing contact", ("one", None)),
    ],
)
def test_source_count_owner_retains_population_expression(text, expected):
    assert _source_count_observation(text) == expected


def test_source_count_single_company_is_not_default_three():
    result = interpret_instruction("Inspect 1 existing company from Ajenda internal CRM records.")
    assert result.requested_quantity == 1


def test_approved_profile_is_a_concrete_read_source_not_a_concept_mention():
    assert _has_scope_signal("Read Ajenda's approved business profile.")
    assert not _has_scope_signal("Think about the approved business profile.")


def test_available_profile_does_not_create_a_requested_context_dependency():
    plain = interpret_instruction("Review four existing companies from Ajenda internal CRM records.")
    contextual = interpret_instruction(
        "Review four existing companies from Ajenda internal CRM records.", profile_context={"business_name": "Fixture"}
    )
    assert contextual.context_requirements == plain.context_requirements == ["internal_crm_source"]
    explicit = interpret_instruction(
        "Use Ajenda's approved business profile to research software companies in Austin.",
        profile_context={"business_name": "Fixture"},
    )
    assert "business_profile" in explicit.context_requirements
