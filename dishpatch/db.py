"""Async database engine, session factory, and a small schema upgrader."""
import logging
from enum import Enum

from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from .config import settings
from .models import Base

log = logging.getLogger(__name__)

engine = create_async_engine(settings.database_url)
Session = async_sessionmaker(engine, expire_on_commit=False)


def _sql_default(value) -> str | None:
    """Render a model's Python-side default as a SQL literal for ALTER TABLE."""
    if isinstance(value, Enum):
        return f"'{value.name}'"  # SQLAlchemy stores enum members by name
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return None


def _add_missing_columns(sync_conn) -> list[str]:
    """Add columns that exist in the models but not in the database yet, so a schema
    change doesn't mean deleting your data. Only handles added columns; renames and
    type changes still need a real migration tool like Alembic."""
    added = []
    insp = inspect(sync_conn)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue  # create_all already made it
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            if hasattr(col.type, "create"):  # Postgres needs the enum type to exist first
                col.type.create(sync_conn, checkfirst=True)
            ddl = f'ALTER TABLE {table.name} ADD COLUMN "{col.name}" {col.type.compile(dialect=sync_conn.dialect)}'
            default = col.default.arg if col.default is not None and col.default.is_scalar else None
            literal = _sql_default(default) if default is not None else None
            if literal is not None:
                ddl += f" DEFAULT {literal}"
            sync_conn.exec_driver_sql(ddl)
            added.append(f"{table.name}.{col.name}")
    return added


async def migrate(target: AsyncEngine) -> list[str]:
    async with target.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        return await conn.run_sync(_add_missing_columns)


async def init_db() -> None:
    added = await migrate(engine)
    if added:
        log.info("Upgraded database, added columns: %s", ", ".join(added))
