---
title: Choosing between SQLite and PostgreSQL
source: https://www.sqlite.org/whentouse.html
tags: database, sqlite, postgresql, choice, scaling
---
# SQLite
SQLite is an embedded, file-based database with no server to run. It is a good default for development, prototypes and low-write single-server applications. Concurrent writes are serialised, so heavy write workloads from many users can contend.

# PostgreSQL
PostgreSQL is a client-server database with strong concurrency, rich types (JSONB, arrays), full-text search and mature tooling. It is the usual choice for multi-user production applications.

# Portability
Writing models with SQLAlchemy and avoiding database-specific SQL lets an application develop on SQLite and deploy on PostgreSQL by changing only the connection URL.
