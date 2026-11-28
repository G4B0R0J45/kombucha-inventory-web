"""Copy the file history into Postgres. One shot, one transaction.

Reads whatever FileStorage would read (FERMENTARIO_DATA_DIR or the project
directory) and writes it to FERMENTARIO_DATABASE_URL. Refuses to run when
the database already has movements, unless --force is passed — and --force
replaces the database history with the files.

The July CSV is a test cut, not live AppSheet data. On cutover day, import
a fresh export into an empty history first, then run this, or point this
script at that directory.

    FERMENTARIO_DATABASE_URL=postgresql://... python3 migrate_to_postgres.py
    FERMENTARIO_DATABASE_URL=postgresql://... python3 migrate_to_postgres.py --force
"""
import os
import sys

from fermentario import FileStorage, InventoryDataError, StorageError
from fermentario.pg_storage import PgStorage

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))


def main():
    force = "--force" in sys.argv[1:]
    database_url = os.environ.get("FERMENTARIO_DATABASE_URL", "").strip()
    if not database_url:
        sys.exit("ERROR: set FERMENTARIO_DATABASE_URL.")

    data_dir = os.environ.get("FERMENTARIO_DATA_DIR", ROOT_DIR)
    files = FileStorage(data_dir)
    try:
        catalog = files.load_catalog()
        movements, notices = files.load_movements()
    except InventoryDataError as e:
        sys.exit(f"ERROR: the files cannot be trusted, so nothing was copied:\n{e}")

    for notice in notices:
        print(notice)

    try:
        database = PgStorage(database_url)
        with database.transaction():
            if database.has_movements() and not force:
                sys.exit(
                    "ERROR: the database already has movements. "
                    "Nothing was written. Pass --force to replace them with the files.")
            database.save_movements(movements)
            database.save_catalog(catalog)
    except StorageError as e:
        sys.exit(f"ERROR: {e}")
    except SystemExit:
        raise

    print(f"Copied {len(movements)} movement(s), "
          f"{len(catalog['flavors'])} flavor(s) and "
          f"{len(catalog['staff'])} staff name(s) from {data_dir}.")


if __name__ == "__main__":
    main()
