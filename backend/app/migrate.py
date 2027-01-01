"""Creates the tables and loads the made-up suppliers and orders. Safe to run again.

Runs once per release, not at start-up, so a new Lambda copy starts faster.
    python -m backend.app.migrate
"""
from . import db, seed


def run():
    db.pool.open()
    db.create_tables()
    with db.connect() as conn:
        seed.load_reference(conn)


if __name__ == "__main__":
    run()
    db.pool.close()
    print("Database is ready.")
