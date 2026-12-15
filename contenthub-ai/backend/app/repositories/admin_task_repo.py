from __future__ import annotations

from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.admin_task import AdminTask
from app.models.website import Website


class AdminTaskRepositoryProtocol(Protocol):
    def list_all(self) -> list[AdminTask]: ...
    def get_by_id(self, task_id: int) -> AdminTask | None: ...
    def get_by_dedupe_key(self, dedupe_key: str) -> AdminTask | None: ...
    def list_system_tasks(self) -> list[AdminTask]: ...
    def create(self, data: dict[str, Any], *, commit: bool = True) -> AdminTask: ...
    def update(
        self, task: AdminTask, data: dict[str, Any], *, commit: bool = True
    ) -> AdminTask: ...
    def delete(self, task: AdminTask, *, commit: bool = True) -> None: ...
    def website_names(self) -> dict[int, str]: ...
    def website_exists(self, website_id: int) -> bool: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...


class SQLAlchemyAdminTaskRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def list_all(self) -> list[AdminTask]:
        return list(self.db.scalars(select(AdminTask).order_by(AdminTask.id.desc())).all())

    def get_by_id(self, task_id: int) -> AdminTask | None:
        return self.db.get(AdminTask, task_id)

    def get_by_dedupe_key(self, dedupe_key: str) -> AdminTask | None:
        return self.db.scalar(select(AdminTask).where(AdminTask.dedupe_key == dedupe_key))

    def list_system_tasks(self) -> list[AdminTask]:
        return list(
            self.db.scalars(
                select(AdminTask).where(
                    AdminTask.source == "system",
                    AdminTask.dedupe_key.is_not(None),
                )
            ).all()
        )

    def create(self, data: dict[str, Any], *, commit: bool = True) -> AdminTask:
        row = AdminTask(**data)
        self.db.add(row)
        if commit:
            self.db.commit()
            self.db.refresh(row)
        else:
            self.db.flush()
        return row

    def update(
        self, task: AdminTask, data: dict[str, Any], *, commit: bool = True
    ) -> AdminTask:
        for key, value in data.items():
            setattr(task, key, value)
        if commit:
            self.db.commit()
            self.db.refresh(task)
        else:
            self.db.flush()
        return task

    def delete(self, task: AdminTask, *, commit: bool = True) -> None:
        self.db.delete(task)
        if commit:
            self.db.commit()

    def website_names(self) -> dict[int, str]:
        rows = self.db.execute(select(Website.id, Website.name)).all()
        return {int(row[0]): str(row[1]) for row in rows}

    def website_exists(self, website_id: int) -> bool:
        return self.db.get(Website, website_id) is not None

    def commit(self) -> None:
        self.db.commit()

    def rollback(self) -> None:
        self.db.rollback()
