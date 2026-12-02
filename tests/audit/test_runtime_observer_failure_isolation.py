"""Audit-only fault injection for committed runtime observations.

These tests run against a pinned later-main checkout. They are not part of
application runtime and never connect to an operational database.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from backend.services.runtime_observation_delivery import observe_after_commit


def _make_source_row(session: Session) -> None:
    session.execute(text("CREATE TABLE source_result (id integer primary key, value text)"))
    session.commit()


def test_executor_rejection_does_not_undo_committed_source(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'executor.db'}")
    with Session(engine) as session:
        _make_source_row(session)
        session.execute(text("INSERT INTO source_result VALUES (1, 'committed')"))
        capacity = MagicMock()
        capacity.acquire.return_value = True
        with (
            patch("backend.services.runtime_observation_delivery._CAPACITY", capacity),
            patch("backend.services.runtime_observation_delivery._EXECUTOR") as executor,
        ):
            executor.submit.side_effect = RuntimeError("observer executor unavailable")
            observe_after_commit(
                session, tenant_id="tenant-a", write=lambda _session: None
            )
            session.commit()
            executor.submit.assert_called_once()
            capacity.release.assert_called_once()
    with Session(engine) as check:
        assert check.scalar(text("SELECT value FROM source_result WHERE id=1")) == "committed"


def test_capacity_exhaustion_drops_observation_but_not_committed_source(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'capacity.db'}")
    with Session(engine) as session:
        _make_source_row(session)
        session.execute(text("INSERT INTO source_result VALUES (1, 'committed')"))
        capacity = MagicMock()
        capacity.acquire.return_value = False
        with (
            patch("backend.services.runtime_observation_delivery._CAPACITY", capacity),
            patch("backend.services.runtime_observation_delivery._EXECUTOR") as executor,
        ):
            observe_after_commit(
                session, tenant_id="tenant-a", write=lambda _session: None
            )
            session.commit()
            executor.submit.assert_not_called()
            capacity.release.assert_not_called()
    with Session(engine) as check:
        assert check.scalar(text("SELECT value FROM source_result WHERE id=1")) == "committed"


def test_observer_delivery_failure_cannot_write_into_source_transaction(tmp_path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'failure.db'}")
    with Session(engine) as session:
        _make_source_row(session)
        session.execute(text("INSERT INTO source_result VALUES (1, 'committed')"))
        broken = MagicMock(side_effect=ValueError("diagnostic write failed"))
        with (
            patch("backend.services.runtime_observation_delivery._EXECUTOR") as executor,
            patch("backend.services.runtime_observation_delivery.activate_tenant_session"),
        ):
            observe_after_commit(session, tenant_id="tenant-a", write=broken)
            session.commit()
            call = executor.submit.call_args
            assert call is not None
            call.args[0](*call.args[1:])
            broken.assert_called_once()

    with Session(engine) as check:
        assert check.scalar(text("SELECT value FROM source_result WHERE id=1")) == "committed"
