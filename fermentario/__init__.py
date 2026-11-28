"""El Fermentario — kombucha inventory, as a reusable package.

Layers (each one only talks to the one below):

    interfaces (inventory_cli.py, import_appsheet.py, app/)
        -> service.InventoryService   operations + memory/disk consistency
            -> core                   pure business rules (no side effects)
            -> storage                files, or Postgres when configured
"""

import os

from . import core
from .service import InventoryService, MovementResult, OpResult
from .storage import FileStorage, InventoryDataError, StorageError

__all__ = ["core", "InventoryService", "MovementResult", "OpResult",
           "FileStorage", "InventoryDataError", "StorageError", "open_storage"]


def open_storage(default_dir):
    """FileStorage in default_dir, unless FERMENTARIO_DATABASE_URL is set.

    FERMENTARIO_DATA_DIR overrides default_dir for the file backend. Postgres
    ignores both directories. psycopg is imported only when the URL is set,
    so the file-only install path does not require it — but requirements.txt
    installs it anyway.
    """
    database_url = os.environ.get("FERMENTARIO_DATABASE_URL", "").strip()
    if database_url:
        from .pg_storage import PgStorage
        return PgStorage(database_url)
    data_dir = os.environ.get("FERMENTARIO_DATA_DIR", default_dir)
    os.makedirs(data_dir, exist_ok=True)
    return FileStorage(data_dir)
