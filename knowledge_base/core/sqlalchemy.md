---
title: SQLAlchemy 2 ORM essentials
source: https://docs.sqlalchemy.org/en/20/
tags: sqlalchemy, orm, database, models, python, sqlite, postgresql
---
# Declarative models
SQLAlchemy 2 uses typed declarative mapping: subclass `DeclarativeBase`, annotate columns with `Mapped[type]` and configure them with `mapped_column(...)`. Primary keys are declared with `primary_key=True`; foreign keys with `ForeignKey("table.column")`.

# Relationships
`relationship()` links mapped classes. A one-to-many link places the foreign key on the "many" side and uses `back_populates` on both classes so each side stays in sync. Use `cascade="all, delete-orphan"` when child rows must be removed with the parent.

# Sessions
Create an engine with `create_engine(url)` and a factory with `sessionmaker(bind=engine)`. In FastAPI, provide a session per request through a dependency that yields the session and closes it afterwards. SQLite needs `connect_args={"check_same_thread": False}` when used from FastAPI.

# Migrations
`Base.metadata.create_all(engine)` creates missing tables but never alters existing ones. Alembic manages schema changes over time with versioned migration scripts.

# Avoiding N+1 queries
Loading related objects inside a loop issues one query per row. Use `selectinload()` or `joinedload()` options to load relationships eagerly when a list endpoint returns nested data.
