"""One request = one transaction, run as the API role with the caller's identity set.
Row-level security in the database does the rest."""
from __future__ import annotations

from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


def _prepare(conn: psycopg.Connection) -> None:
    conn.execute("set search_path = vdr, public")
    conn.commit()


class Database:
    def __init__(self, dsn: str):
        self.pool = ConnectionPool(dsn, min_size=1, max_size=10, configure=_prepare, kwargs={"row_factory": dict_row}, open=True)

    @contextmanager
    def tx(self, account_id: str | None = None):
        with self.pool.connection() as conn, conn.transaction():
            if account_id:
                conn.execute("select set_config('vdr.account_id', %s, true)", (account_id,))
            yield conn

    def close(self) -> None:
        self.pool.close()
