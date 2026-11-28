"""PostgreSQL persistence for El Fermentario.

Same five operations as FileStorage, plus a transaction() that is the real
unit of work: one advisory lock so two workers cannot both approve the same
exit, then COMMIT. Stock is still not stored. The service reloads the
history inside that lock and replays it with core.compute_stock.

Rows come back in the shape core.py already expects: movement fields are
strings, catalog minimums are ints. Set FERMENTARIO_DATABASE_URL to use
this class. Login is a later step; this module does not know who the user is.
"""

import contextlib
import contextvars

import psycopg
from psycopg.pq import TransactionStatus

from . import core
from .storage import InventoryDataError, StorageError

# Released automatically when the transaction ends. One lock for the whole
# inventory: a kombucha workshop does not need row-level parallelism, and
# FIFO is a replay of the whole history anyway.
_LOCK_KEY = 748293165011

# The connection that transaction() opened for this task. Nested service
# calls reuse it instead of committing halfway.
_txn_conn = contextvars.ContextVar("fermentario_pg_conn", default=None)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS flavors (
    name text PRIMARY KEY,
    minimum_stock integer NOT NULL CHECK (minimum_stock >= 0)
);
CREATE TABLE IF NOT EXISTS staff (
    name text PRIMARY KEY,
    position integer NOT NULL
);
CREATE TABLE IF NOT EXISTS movements (
    movement_id integer PRIMARY KEY CHECK (movement_id > 0),
    date_time text NOT NULL,
    staff_name text NOT NULL,
    flavor_name text NOT NULL,
    lot_number text NOT NULL DEFAULT '',
    movement_type text NOT NULL CHECK (movement_type IN ('entry', 'exit')),
    bottle_quantity integer NOT NULL CHECK (bottle_quantity > 0),
    note text NOT NULL DEFAULT '',
    CHECK (movement_type <> 'entry' OR length(btrim(lot_number)) > 0),
    CHECK (upper(lot_number) NOT LIKE 'FLAVOR:%')
);
CREATE INDEX IF NOT EXISTS movements_flavor_id_idx
    ON movements (flavor_name, movement_id);
"""


class PgStorage:
    """Catalog + movement history in Postgres.

    `shared` tells the service to reload inside every transaction. Two
    processes do not share memory, so the in-memory copy is only a cache
    for the duration of one call.
    """

    shared = True

    def __init__(self, database_url):
        if not database_url:
            raise StorageError("FERMENTARIO_DATABASE_URL is empty.")
        self.url = database_url
        self._ensure_schema()

    def _ensure_schema(self):
        # execute() prepares one statement. Split on semicolons; none of
        # these statements contain one inside a literal.
        statements = [part.strip() for part in _SCHEMA.split(";") if part.strip()]
        try:
            with psycopg.connect(self.url) as conn:
                for statement in statements:
                    conn.execute(statement)
                conn.commit()
        except psycopg.Error as e:
            raise StorageError(f"could not prepare the database ({e})") from e

    @contextlib.contextmanager
    def transaction(self):
        """One writer at a time, across every process that uses this database.
        Re-entrant: a service method may call another while the lock is held.
        A statement that fails aborts the transaction; exiting without an
        exception still rolls back in that case, because the service catches
        StorageError and returns a result instead of raising."""
        if _txn_conn.get() is not None:
            yield
            return

        try:
            conn = psycopg.connect(self.url)
        except psycopg.Error as e:
            raise StorageError(f"could not connect to the database ({e})") from e

        token = _txn_conn.set(conn)
        try:
            # Autocommit is off, so this statement opens the transaction.
            # The lock lasts until commit or rollback.
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
            yield
            if conn.info.transaction_status == TransactionStatus.INERROR:
                conn.rollback()
            else:
                conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            _txn_conn.reset(token)
            conn.close()

    def _run(self, fn):
        """Runs fn(conn). Joins the open transaction, or commits its own."""
        current = _txn_conn.get()
        if current is not None:
            try:
                return fn(current)
            except StorageError:
                raise
            except psycopg.Error as e:
                raise StorageError(str(e)) from e

        try:
            with psycopg.connect(self.url) as conn:
                try:
                    result = fn(conn)
                    conn.commit()
                    return result
                except StorageError:
                    conn.rollback()
                    raise
                except psycopg.Error as e:
                    conn.rollback()
                    raise StorageError(str(e)) from e
        except StorageError:
            raise
        except psycopg.Error as e:
            raise StorageError(f"could not connect to the database ({e})") from e

    def has_movements(self):
        """True when the history table already has rows. The one-shot
        migration refuses to overwrite a database that is already in use."""
        def op(conn):
            row = conn.execute("SELECT EXISTS (SELECT 1 FROM movements)").fetchone()
            return bool(row[0])
        return self._run(op)

    # --------------------------------------------------------
    # CATALOG
    # --------------------------------------------------------
    def load_catalog(self):
        def op(conn):
            flavors = {}
            for name, minimum in conn.execute(
                    "SELECT name, minimum_stock FROM flavors"):
                flavors[name] = {"minimum_stock": int(minimum)}
            staff = [row[0] for row in conn.execute(
                "SELECT name FROM staff ORDER BY position, name")]
            data = {"flavors": flavors, "staff": staff}
            problems = core.validate_catalog(data)
            if problems:
                raise InventoryDataError(
                    "The database catalog failed validation:\n  - "
                    + "\n  - ".join(problems))
            return data
        return self._run(op)

    def save_catalog(self, catalog):
        """Replaces the catalog tables. Movements are not touched, so a
        flavor rename must update the history in the same transaction."""
        flavor_rows = [
            (name, int(record["minimum_stock"]))
            for name, record in catalog["flavors"].items()
        ]
        staff_rows = list(enumerate(catalog["staff"]))

        def op(conn):
            conn.execute("DELETE FROM staff")
            conn.execute("DELETE FROM flavors")
            with conn.cursor() as cur:
                if flavor_rows:
                    cur.executemany(
                        "INSERT INTO flavors (name, minimum_stock) VALUES (%s, %s)",
                        flavor_rows)
                if staff_rows:
                    cur.executemany(
                        "INSERT INTO staff (position, name) VALUES (%s, %s)",
                        staff_rows)
        self._run(op)

    # --------------------------------------------------------
    # MOVEMENT HISTORY
    # --------------------------------------------------------
    def load_movements(self):
        """Returns (movements, notices). notices is always empty: there is
        no legacy CSV header to upgrade. Order is movement_id, which is the
        FIFO order — not the date."""
        def op(conn):
            movements = []
            rows = conn.execute(
                """SELECT movement_id, date_time, staff_name, flavor_name,
                          lot_number, movement_type, bottle_quantity, note
                   FROM movements ORDER BY movement_id""")
            for row in rows:
                movements.append({
                    "movement_id": str(row[0]),
                    "date_time": row[1],
                    "staff_name": row[2],
                    "flavor_name": row[3],
                    "lot_number": row[4],
                    "movement_type": row[5],
                    "bottle_quantity": str(row[6]),
                    "note": row[7] if row[7] is not None else "",
                })
            problems = core.validate_movements(movements)
            if problems:
                raise InventoryDataError(
                    "The movement history in the database failed validation:\n  - "
                    + "\n  - ".join(problems))
            return movements
        return self._run(op), []

    def save_movements(self, movements):
        """Rewrites the history. Used by edits, deletes and renames. The
        caller is inside transaction(), so this is not committed on its own."""
        rows = [_movement_tuple(movement) for movement in movements]

        def op(conn):
            conn.execute("DELETE FROM movements")
            if rows:
                with conn.cursor() as cur:
                    cur.executemany(
                        """INSERT INTO movements (
                               movement_id, date_time, staff_name, flavor_name,
                               lot_number, movement_type, bottle_quantity, note)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                        rows)
        self._run(op)

    def append_movement(self, movement):
        row = _movement_tuple(movement)

        def op(conn):
            conn.execute(
                """INSERT INTO movements (
                       movement_id, date_time, staff_name, flavor_name,
                       lot_number, movement_type, bottle_quantity, note)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                row)
        self._run(op)


def _movement_tuple(movement):
    try:
        movement_id = int(movement["movement_id"])
        quantity = int(movement["bottle_quantity"])
    except (KeyError, TypeError, ValueError) as e:
        raise StorageError(f"movement row is not storable ({e})") from e
    return (
        movement_id,
        movement["date_time"],
        movement["staff_name"],
        movement["flavor_name"],
        movement["lot_number"],
        movement["movement_type"],
        quantity,
        movement.get("note") or "",
    )
