"""One small connection pool. `with connect() as db` is one transaction: all saved, or none."""
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from . import config

pool = ConnectionPool(config.DATABASE_URL, min_size=0, max_size=5, open=False,
                      kwargs={"row_factory": dict_row}, check=ConnectionPool.check_connection)


def connect():
    return pool.connection()


def create_tables():
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(1)")  # two copies may start together
        db.execute(Path(__file__).with_name("schema.sql").read_text())
