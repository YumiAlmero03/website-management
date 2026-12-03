from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.dialects.mysql import dialect
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.repositories.scan_log_repo import SQLAlchemyScanLogRepository


def test_scan_enqueue_locks_website_and_rechecks_active_scan_before_insert() -> None:
    db = Mock(spec=Session)
    db.scalar.side_effect = [SimpleNamespace(status="active", name="Test website"), 51]
    repository = SQLAlchemyScanLogRepository(db)

    with pytest.raises(ConflictError, match="A scan is already active"):
        repository.create(
            website_id=7, scan_method="http", trigger_type="manual", exclusive=True,
        )

    site_query, active_query = (
        str(call.args[0].compile(dialect=dialect())) for call in db.scalar.call_args_list
    )
    assert "FROM websites" in site_query and "FOR UPDATE" in site_query
    assert "FROM website_scan_logs" in active_query and "FOR UPDATE" in active_query
    db.add.assert_not_called()
    db.commit.assert_not_called()
    db.rollback.assert_called_once()


def test_scan_enqueue_commits_the_single_pending_row_after_locks() -> None:
    db = Mock(spec=Session)
    db.scalar.side_effect = [SimpleNamespace(status="active", name="Test website"), None]
    repository = SQLAlchemyScanLogRepository(db)

    row = repository.create(
        website_id=7, scan_method="http", trigger_type="automation", exclusive=True,
    )

    assert row.status == "pending"
    assert row.website_id == 7
    assert [call[0] for call in db.method_calls] == ["scalar", "scalar", "add", "commit", "refresh"]
