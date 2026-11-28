"""Application state for the web layer.

Two things live here:

  1. A single InventoryService instance, created once at startup.
  2. A lock that serializes access to it inside this process.

The lock stays even with Postgres. Endpoints are plain `def` functions, so
FastAPI runs them in a threadpool, and one service object is not safe for
two threads at once. Across processes the database lock does the same job:
PgStorage.transaction() takes an advisory lock and the service reloads the
history inside it. Without FERMENTARIO_DATABASE_URL the files are still one
process — do not run several workers against the same CSV.
"""

import os
import threading

from fermentario import InventoryService, open_storage

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_service = None
_lock = threading.Lock()


def init_service():
    """Creates and loads the single service instance. Called once at startup.
    Propagates InventoryDataError (and StorageError, if the database is
    unreachable) untouched: bad data or a dead database must refuse to start
    rather than serve wrong numbers. Returns the informational notices from
    loading."""
    global _service
    service = InventoryService(open_storage(ROOT_DIR))
    notices = service.load()
    _service = service
    return notices


def get_service():
    """FastAPI dependency: yields the shared service with the lock held for
    the whole request, so each operation is atomic against the others."""
    if _service is None:  # pragma: no cover - guarded by startup
        raise RuntimeError("Service not initialised; startup did not run.")
    with _lock:
        yield _service
