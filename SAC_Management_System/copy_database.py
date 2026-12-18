"""Copy every SAC table from the old database into a new, empty one.

The old database is only read, never changed, so it stays as a full backup.
The links come from environment variables and are never printed:
    SAC_COPY_FROM  old database (e.g. Neon)
    SAC_COPY_TO    new database (e.g. Supabase)
Use move_to_supabase.ps1, which asks for both links with hidden input.
"""
import os
import sys

from sqlalchemy import create_engine, func, inspect, select, text

BATCH_ROWS = 200
FILE_BATCH_ROWS = 20  # stored_file rows carry whole uploaded files


def engine_for(url, sac):
    if url.startswith(("postgres://", "postgresql://", "postgresql+psycopg://")):
        url = sac.clean_postgres_url(url)
    return create_engine(url, **sac.database_engine_options(url))


def host_of(engine):
    return engine.url.host or engine.url.database or "local file"


def counts_match(source, target, tables, source_tables, target_tables):
    with source.connect() as src, target.connect() as dst:
        for table in tables:
            if table.name not in source_tables:
                continue
            if table.name not in target_tables:
                return False
            old = src.execute(select(func.count()).select_from(table)).scalar()
            new = dst.execute(select(func.count()).select_from(table)).scalar()
            if old != new:
                return False
    return True


def main():
    source_url = os.environ.pop("SAC_COPY_FROM", "").strip()
    target_url = os.environ.pop("SAC_COPY_TO", "").strip()
    if not source_url or not target_url:
        sys.exit("Both SAC_COPY_FROM and SAC_COPY_TO must be set.")
    if source_url == target_url:
        sys.exit("Old and new database links are the same. Nothing was copied.")

    # Load the app against the local SQLite file only, to read the table definitions.
    for name in ("SAC_DATABASE_URL", "DATABASE_URL", "POSTGRES_URL"):
        os.environ.pop(name, None)
    import app as sac

    tables = sac.db.metadata.sorted_tables
    source = engine_for(source_url, sac)
    target = engine_for(target_url, sac)
    print(f"Old database: {host_of(source)}")
    print(f"New database: {host_of(target)}")

    source_tables = set(inspect(source).get_table_names())
    if "user" not in source_tables or "student" not in source_tables:
        sys.exit("The old database link does not look like the SAC database. Nothing was copied.")

    with target.connect() as conn:
        existing = set(inspect(conn).get_table_names())
        filled = [
            table.name for table in tables
            if table.name in existing and conn.execute(select(func.count()).select_from(table)).scalar()
        ]
    if filled:
        if counts_match(source, target, tables, source_tables, existing):
            print("Already copied earlier: every table has the same number of rows in both databases.")
            return
        sys.exit(
            f"The new database already has different data in '{filled[0]}'. "
            "Nothing was copied, so no data was overwritten."
        )

    sac.db.metadata.create_all(target)

    with source.connect() as src, target.begin() as dst:
        for table in tables:
            if table.name not in source_tables:
                print(f"  {table.name}: not in the old database, left empty")
                continue
            old_columns = {column["name"] for column in inspect(src).get_columns(table.name)}
            columns = [column for column in table.columns if column.name in old_columns]
            batch_size = FILE_BATCH_ROWS if table.name == "stored_file" else BATCH_ROWS
            copied = 0
            result = src.execution_options(stream_results=True).execute(select(*columns))
            while True:
                rows = result.fetchmany(batch_size)
                if not rows:
                    break
                dst.execute(table.insert(), [dict(row._mapping) for row in rows])
                copied += len(rows)
            print(f"  {table.name}: {copied} rows")

        if target.dialect.name == "postgresql":
            for table in tables:
                if "id" not in table.columns:
                    continue
                dst.execute(
                    text(
                        "SELECT setval(pg_get_serial_sequence(:table, 'id'), "
                        f"COALESCE((SELECT MAX(id) FROM {target.dialect.identifier_preparer.quote(table.name)}), 0) + 1, false)"
                    ),
                    {"table": f'"{table.name}"' if table.name == "user" else table.name},
                )

    with source.connect() as src, target.connect() as dst:
        for table in tables:
            if table.name not in source_tables:
                continue
            old = src.execute(select(func.count()).select_from(table)).scalar()
            new = dst.execute(select(func.count()).select_from(table)).scalar()
            if old != new:
                sys.exit(f"Check failed: '{table.name}' has {old} rows in the old database but {new} in the new one.")
    print("Copy finished and checked: every table has the same number of rows in both databases.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # keep the message short: no row data, no links
        reason = getattr(error, "orig", None) or error
        sys.exit(f"Copy stopped, nothing was saved in the new database: {type(reason).__name__}: "
                 f"{str(reason).splitlines()[0][:300]}")
