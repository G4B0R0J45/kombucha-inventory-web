# CLAUDE.md — working notes for this repository

Context for AI assistants (and humans) working on El Fermentario Web.

## What this is

Inventory control for an artisanal kombucha business. A reusable Python core
with two interfaces over it: a terminal program and a FastAPI HTTP API.

## Layering (do not break)

```
interfaces (inventory_cli.py, import_appsheet.py, app/)  ->  service  ->  core / storage
```

- `fermentario/core.py` — **pure business logic. No I/O whatsoever**: no
  `print`, no `input`, no files, no logging. Only data in, data out. This is
  what makes it testable and shared. Keep it that way.
- `fermentario/storage.py` — file persistence. `fermentario/pg_storage.py` —
  the same operations on Postgres. Both raise `InventoryDataError` /
  `StorageError`; neither prints. `open_storage()` picks Postgres when
  `FERMENTARIO_DATABASE_URL` is set.
- `fermentario/service.py` — the operations every interface calls. Owns the
  in-memory state and the invariant **memory always matches what was
  committed** (save first; roll back memory when the save fails). On a
  shared backend it reloads inside `storage.transaction()` before applying
  a rule, so two workers cannot both pass the same stock check. Returns
  `OpResult` / `MovementResult`, never prints.
- `app/` (FastAPI) and `inventory_cli.py` — the ONLY places with transport
  concerns (HTTP, `input`/`print`). No business rules here.

When adding a feature, put each part in the lowest layer it belongs to: a
rule goes in `core`, a persisted operation in `service`, a persistence detail
in `storage`, and only the request/response wiring in an interface.

## Non-negotiable invariants

1. **History is the source of truth.** Never store computed stock; derive it
   by replaying the movements (CSV or the `movements` table). The catalog
   is flavors, minimums and staff only.
2. **Exits store no lot number.** FIFO decides; a stored lot would be a
   contradictable second copy.
3. **Never serve/compute from unvalidated data.** Validate on load; refuse to
   run/start on corruption with a precise reason.
4. **Atomic, reversible writes.** Files: temp file + `os.replace`. Postgres:
   one transaction around the read-check-write, plus `pg_advisory_xact_lock`.
   Roll back memory if the write fails.
5. The `FLAVOR:` prefix is reserved for flavor QR labels; lot codes must not
   start with it.

## Conventions

- Python, standard library first. Descriptive names, comments explain *why*.
- The data files live at the repo root by default; override with
  `FERMENTARIO_DATA_DIR`. They are git-ignored. `FERMENTARIO_DATABASE_URL`
  switches every interface to Postgres. Do not run several workers on the CSV.
- Login is not implemented. Do not sign movements from a client-supplied id
  until that step exists.

## Run & test

```bash
uvicorn app.main:app --reload     # API + docs at /docs
python3 inventory_cli.py          # terminal, same data
python3 test_api.py               # end-to-end API checks (uses a temp data dir)
python3 test_shared.py            # two workers, one history, one exit wins
```

## Roadmap (current: storage step of 5 done, login still open)

1. ✅ Extract core from the CLI.  2. ✅ Importer shares core.
3. ✅ FastAPI over the service.  4. ✅ PWA frontend + QR scanning.
5. ✅ Postgres via `FERMENTARIO_DATABASE_URL`.  ⬜ Login that signs each movement.
