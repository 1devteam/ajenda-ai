"""Private semantic terms only participate after conflict-free selection."""

from backend.services.mission_composition.semantic_lattice.definitions import (
    SemanticSelection,
    TenantSemanticOverride,
)
from backend.services.mission_composition.semantic_lattice.tenant_overlays import matched_tenant_terms


def test_private_term_requires_exact_selection() -> None:
    override = TenantSemanticOverride(
        concept_id="qualification", aliases=("lead audit",),
        source_reference="test", version="1.0.0",
    )
    selected = SemanticSelection(
        concepts=("qualification",), matched_terms=("lead audit",), tenant_overrides=(override,)
    )
    assert matched_tenant_terms(selected, "qualification") == ("lead audit",)
    assert matched_tenant_terms(selected, "calendar") == ()
    assert matched_tenant_terms(selected.model_copy(update={"conflicts": ("ambiguous",)}), "qualification") == ()
    assert matched_tenant_terms(selected.model_copy(update={"matched_terms": ()}), "qualification") == ()
