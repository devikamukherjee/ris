"""SQLite engine, schema creation, and loading the site back out of the database."""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import Session, SQLModel, create_engine, select

import app.models  # noqa: F401  (registers every table on SQLModel.metadata)
from app.fixtures import SITE_MODELS, SiteData


def make_engine(db_path: Path) -> Engine:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})


def init_db(engine: Engine) -> None:
    from app.audit.log import install_triggers

    SQLModel.metadata.create_all(engine)
    install_triggers(engine)


def load_site_from_db(session: Session) -> SiteData | None:
    """Everything the rule engine may read, or None if the database hasn't been seeded."""
    data = {}
    for f in fields(SiteData):
        model = SITE_MODELS[f.name]
        # Copies, so nothing stays attached to (or expires with) the session.
        data[f.name] = [model.model_validate(r.model_dump()) for r in session.exec(select(model))]
    if not data["permits"]:
        return None
    data["events"].sort(key=lambda e: e.id)
    return SiteData(**data)
