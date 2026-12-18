"""One topology contract for the Alembic history shipped with Ajenda."""

from itertools import pairwise

from alembic.config import Config
from alembic.script import ScriptDirectory


def test_shipped_migrations_form_one_complete_linear_history() -> None:
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    heads = script.get_heads()
    assert len(heads) == 1
    history = list(script.walk_revisions())
    assert history[0].revision == heads[0]
    assert history[-1].down_revision is None
    assert len(script.get_bases()) == 1
    assert all(0 < len(revision.revision) <= 32 for revision in history)
    assert len({revision.revision for revision in history}) == len(history)
    for child, parent in pairwise(history):
        assert child.down_revision == parent.revision
    # Security revisions are historical anchors, not a second current-head registry.
    revisions = {revision.revision: revision for revision in history}
    assert revisions["0051_primary_tenant_isolation"].down_revision == "0050_runtime_queue_dispatches"
    assert revisions["0052_stripe_receipt_isolation"].down_revision == "0051_primary_tenant_isolation"
