"""Cumulative TGSE lineage dependency proof."""

import pytest

from backend.services.ontology.evidence_lineage import (
    EvidenceLineage,
    EvidenceLineageResolution,
    EvidenceOriginType,
    EvidenceSourceIdentity,
    derive_evidence_lineage_from_parents,
    derived_evidence_lineage,
)


def source(evidence_id: str, record_id: str) -> EvidenceLineage:
    return EvidenceLineage(
        artifact_evidence_id=evidence_id,
        origin_type=EvidenceOriginType.SOURCE_OBSERVATION,
        source_identity=EvidenceSourceIdentity(source_system="test", source_record_id=record_id),
        root_evidence_ids=(evidence_id,),
        resolution=EvidenceLineageResolution.KNOWN,
    )


def test_multi_parent_derivation_keeps_both_roots_without_double_counting() -> None:
    left, right = source("left", "one"), source("right", "two")
    result = derive_evidence_lineage_from_parents(
        artifact_evidence_id="child", parents=(right, left, right)
    )
    assert result.parent_evidence_ids == ("left", "right")
    assert result.root_evidence_ids == ("left", "right")
    assert result.source_identity is None
    assert result.resolution == EvidenceLineageResolution.KNOWN
    assert result == derive_evidence_lineage_from_parents(
        artifact_evidence_id="child", parents=(left, right)
    )


def test_unknown_parent_cannot_be_promoted_to_known() -> None:
    unknown = EvidenceLineage(artifact_evidence_id="unknown")
    result = derive_evidence_lineage_from_parents(
        artifact_evidence_id="child", parents=(source("known", "one"), unknown)
    )
    assert result.resolution == EvidenceLineageResolution.PARTIAL
    assert derived_evidence_lineage(artifact_evidence_id="single", parent=unknown).resolution == EvidenceLineageResolution.PARTIAL


def test_reject_conflicting_or_cyclic_lineage() -> None:
    with pytest.raises(ValueError):
        derive_evidence_lineage_from_parents(artifact_evidence_id="child", parents=())
    with pytest.raises(ValueError):
        derive_evidence_lineage_from_parents(
            artifact_evidence_id="child", parents=(source("same", "one"), source("same", "two"))
        )
    with pytest.raises(ValueError):
        derive_evidence_lineage_from_parents(artifact_evidence_id="left", parents=(source("left", "one"),))
