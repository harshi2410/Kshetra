# Kshetra Docker Development Environment & Database Migration Guide

## 1. Current Schema Initialization & Migration Behavior

Inspecting `backend/app/main.py`, `backend/app/db/init_db.py`, `backend/app/db/session.py`, and `backend/alembic/versions/` shows the exact startup sequence used by Kshetra:

1. **Startup Lifespan (`backend/app/main.py`)**:
   - Calls `init_db()` from `app.db.init_db`.
   - Calls `recover_interrupted_land_plan_jobs()` from `app.services.land_plan_service`, which safely marks any in-flight Phase 4 jobs interrupted by a process restart as recoverable without deleting uploads or jobs.
   - On shutdown, calls `close_redis_client()` to cleanly close any lazily initialized Redis pool.

2. **Non-Destructive Initialization (`backend/app/db/init_db.py`)**:
   - `Base.metadata.create_all(bind=engine)`: Creates any missing tables registered under `app.models` (`checkfirst=True` by default; never drops or resets existing tables).
   - `migrate_columns()`: Runs non-destructive `ALTER TABLE ... ADD COLUMN` checks (using `PRAGMA table_info` on SQLite and `ADD COLUMN IF NOT EXISTS` on PostgreSQL) for columns added after initial table creation on `projects`, `project_plots`, and `layout_sources`.
   - `seed_initial_data_if_empty()`: Inserts baseline projects, plots, brokers, customers, and payments **only** when the respective tables have `count() == 0`. Existing records are never overwritten.
   - `ensure_db_initialized()` (called in `get_db()`): Retries `init_db()` once if startup initialization failed (for example, while a remote database was waking up).

3. **Alembic Status (`backend/alembic/versions/`)**:
   - `a407087c09ab_create_project_schema_v1.py` is a no-op base revision (`pass`) because core tables (`projects`, `users`, `crm_*`, etc.) are created by `Base.metadata.create_all(bind=engine)`.
   - Subsequent revisions (`67f5f5b8299a`, `dc19e11ecd80`, `9b3e4f21a105`, `c4d8e2f910ab`, `e7a1c3d590bc`) define incremental schema additions (jobs, artifacts, workspaces, drafts, Phase 4 land plans, and Phase 5 autonomous layout tables).
   - Because `a407087c09ab` does not create the base tables, `init_db()` remains the authoritative initializer for fresh databases (including the isolated Docker PostgreSQL database `kshetra_dev`). Avoid introducing a separate conflicting schema creation script.

## 2. Isolation Between Local Database and Docker PostgreSQL

- **Local `npm run dev`**: Continues using the existing local database configuration (`DATABASE_URL` in root/backend `.env`, e.g., local `landos.db` SQLite or local PostgreSQL) without requiring Docker or Redis.
- **Docker Compose (`compose.yaml`)**:
  - `postgres` runs `postgres:16.6-alpine` with an isolated database (`kshetra_dev` by default) stored in the Docker named volume `postgres_data`.
  - Host port defaults to `5433:5432` (`POSTGRES_HOST_PORT`) so it does not collide with any local PostgreSQL running on port `5432`.
  - `backend` reaches PostgreSQL at `postgres:5432` via Docker Compose service DNS.
  - Runtime files (`backend/uploads`, `backend/storage/land_plans`, `backend/app/db/json_store`, and `storage/`) are stored in Docker named volumes (`backend_uploads`, `backend_land_plans`, `backend_json_store`, `backend_app_storage`) so container recreation preserves uploads without modifying host directories.
  - **Routine lifecycle rule**: Use `docker compose down` (never `docker compose down -v`) during routine restarts so persistent volumes are preserved.

## 3. Migrating Existing SQLite (`landos.db`) Data to PostgreSQL Later

When you are ready to copy existing local SQLite data into the Docker (or hosted) PostgreSQL database, do so non-destructively while keeping `landos.db` intact as a read-only source backup:

### Option A: Python SQLAlchemy Copy Script (Recommended for Schema Parity)
1. Back up `landos.db` first (`Copy-Item landos.db landos.db.bak`).
2. Start `postgres` and `backend` once so `init_db()` creates the empty target tables on PostgreSQL (`kshetra_dev`).
3. Ensure target PostgreSQL tables are empty (or truncate only if intentionally re-importing into a fresh dev DB) so seeded IDs do not collide.
4. Use a one-off read-only SQLAlchemy script with two engines (`sqlite:///./landos.db` source and `postgresql://...` target):
   - Reflect `Base.metadata.sorted_tables` so tables are copied in foreign-key dependency order (`users` -> `user_credentials` -> `workspaces` -> `workspace_members` -> `projects` -> child project tables -> `land_plan_uploads` -> `land_plan_jobs` -> `autonomous_layout_*`, `crm_*`).
   - Read rows in batches from SQLite and insert into PostgreSQL inside transactions.
   - Verify row counts per table between SQLite and PostgreSQL before switching any production/dev traffic.

### Option B: `pgloader` (Data-Only Load After Schema Initialization)
1. Let `init_db()` initialize the PostgreSQL schema first so SQLAlchemy column types and constraints match.
2. Run `pgloader` with `--with "data only"` against a **copy** of `landos.db` targeting PostgreSQL, then verify row counts and check that `project_plots`, `users`, `workspaces`, and `land_plan_jobs` match.
