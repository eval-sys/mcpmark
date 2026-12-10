"""
PostgreSQL Data Loading Utilities for MCPMark Tasks
===================================================

Common utilities for loading data into PostgreSQL databases from CSV files
and setting up schemas in prepare_environment.py scripts.
"""

import csv
import os
import psycopg2
from pathlib import Path
from psycopg2 import sql
from typing import Dict, List, Any, Optional, Tuple
import logging

logger = logging.getLogger(__name__)


def get_connection_params() -> dict:
    """Get database connection parameters from environment variables."""
    return {
        "host": os.getenv("POSTGRES_HOST", "localhost"),
        "port": int(os.getenv("POSTGRES_PORT", 5432)),
        "database": os.getenv("POSTGRES_DATABASE"),
        "user": os.getenv("POSTGRES_USERNAME"),
        "password": os.getenv("POSTGRES_PASSWORD"),
    }


def execute_schema_sql(conn, schema_sql: str):
    """Execute schema SQL with proper error handling."""
    with conn.cursor() as cur:
        cur.execute(schema_sql)
        conn.commit()
        logger.info("✅ Database schema created successfully")


def load_csv_to_table(
    conn, 
    csv_file_path: Path, 
    table_name: str, 
    columns: Optional[List[str]] = None,
    skip_header: bool = True
):
    """
    Load CSV data into a PostgreSQL table.
    
    Args:
        conn: Database connection
        csv_file_path: Path to CSV file
        table_name: Target table name
        columns: List of column names (if None, uses all columns)
        skip_header: Whether to skip the first row
    """
    if not csv_file_path.exists():
        raise FileNotFoundError(f"CSV file not found: {csv_file_path}")
    
    with conn.cursor() as cur:
        with open(csv_file_path, 'r', encoding='utf-8') as f:
            csv_reader = csv.reader(f)
            
            # Skip header if needed
            if skip_header:
                next(csv_reader)
            
            # Build COPY command
            if columns:
                copy_sql = f"COPY {table_name} ({', '.join(columns)}) FROM STDIN WITH CSV"
            else:
                copy_sql = f"COPY {table_name} FROM STDIN WITH CSV"
            
            # Reset file pointer and copy data
            f.seek(0)
            if skip_header:
                next(csv.reader(f))  # Skip header again
            
            cur.copy_expert(copy_sql, f)
            
        conn.commit()
        logger.info(f"✅ Loaded data from {csv_file_path.name} into {table_name}")


def insert_data_from_dict(conn, table_name: str, data: List[Dict[str, Any]]):
    """
    Insert data from a list of dictionaries into a table.
    
    Args:
        conn: Database connection
        table_name: Target table name
        data: List of dictionaries with column_name: value pairs
    """
    if not data:
        return
    
    # Get column names from first record
    columns = list(data[0].keys())
    placeholders = ', '.join(['%s'] * len(columns))
    columns_str = ', '.join(columns)
    
    insert_sql = f"INSERT INTO {table_name} ({columns_str}) VALUES ({placeholders}) ON CONFLICT DO NOTHING"
    
    with conn.cursor() as cur:
        for row in data:
            values = [row[col] for col in columns]
            cur.execute(insert_sql, values)
        
        conn.commit()
        logger.info(f"✅ Inserted {len(data)} rows into {table_name}")


def create_table_with_data(
    conn, 
    table_name: str, 
    schema_sql: str, 
    data: Optional[List[Dict[str, Any]]] = None,
    data_from_csv: Optional[Path] = None
):
    """
    Create a table and optionally load data.
    
    Args:
        conn: Database connection
        table_name: Table name
        schema_sql: CREATE TABLE SQL statement
        data: Optional list of dictionaries to insert
        data_from_csv: Optional CSV file to load
    """
    with conn.cursor() as cur:
        # Create table
        cur.execute(schema_sql)
        logger.info(f"✅ Created table {table_name}")
        
        # Load data if provided
        if data:
            insert_data_from_dict(conn, table_name, data)
        elif data_from_csv:
            load_csv_to_table(conn, data_from_csv, table_name)


def setup_database_with_config(setup_config: Dict[str, Any]):
    """
    Set up database using a configuration dictionary.
    
    Args:
        setup_config: Dictionary with 'tables' key containing table configurations
        
    Example config:
    {
        "tables": {
            "artists": {
                "schema": "CREATE TABLE artists (id SERIAL PRIMARY KEY, name VARCHAR(120))",
                "data": [{"id": 1, "name": "Iron Maiden"}],
                "data_from_csv": "data/artists.csv"  # alternative to data
            }
        }
    }
    """
    conn_params = get_connection_params()
    if not conn_params["database"]:
        raise ValueError("❌ No database specified in POSTGRES_DATABASE environment variable")
    
    try:
        conn = psycopg2.connect(**conn_params)
        
        for table_name, config in setup_config["tables"].items():
            schema_sql = config["schema"]
            data = config.get("data")
            csv_file_path = None
            
            # Handle CSV file path
            if "data_from_csv" in config:
                csv_file_path = Path(config["data_from_csv"])
                if not csv_file_path.is_absolute():
                    # Assume relative to current working directory (task directory)
                    csv_file_path = Path.cwd() / csv_file_path
            
            create_table_with_data(
                conn, 
                table_name, 
                schema_sql, 
                data=data, 
                data_from_csv=csv_file_path
            )
        
        conn.close()
        logger.info("🎉 Database setup completed successfully")
        
    except psycopg2.Error as e:
        logger.error(f"❌ Database error during setup: {e}")
        raise
    except Exception as e:
        logger.error(f"❌ Setup error: {e}")
        raise


# ---------------------------------------------------------------------------
# Source-table integrity checks for verifiers
# ---------------------------------------------------------------------------
#
# Most verifiers compute their expected answer with a ground-truth query that
# reads the task database *after* the agent has finished. If the agent empties
# or rewrites the source tables, the expected answer changes with it, and an
# empty output table can "match" an empty expected result (see issue #278).
#
# ``check_source_tables_unchanged`` closes that gap: it compares each source
# table the ground truth depends on against the template database the task
# database was cloned from. The harness exports the template name in
# ``POSTGRES_TEMPLATE_DATABASE`` (see ``PostgresTaskManager.run_verification``).

TEMPLATE_DATABASE_ENV = "POSTGRES_TEMPLATE_DATABASE"


def _resolve_table(cur, table: str) -> Optional[Tuple[str, str]]:
    """Return ``(schema, name)`` for ``table``, or None if it does not exist.

    ``table`` is either ``"schema.table"`` or a bare table name. A bare name is
    resolved through the connection's search_path, exactly as the unqualified
    names in the ground-truth queries are. Names are case-sensitive.
    """
    schema, sep, name = table.partition(".")
    if sep and (not schema or not name):
        raise ValueError(f"Invalid table name {table!r}")
    if sep:
        return schema, name
    cur.execute(
        """
        SELECT n.nspname, c.relname
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE c.oid = to_regclass(quote_ident(%s))
        """,
        (table,),
    )
    row = cur.fetchone()
    return (row[0], row[1]) if row else None


def _table_columns(cur, schema: str, name: str) -> List[str]:
    """Return the table's live column names in definition order."""
    cur.execute(
        """
        SELECT a.attname
        FROM pg_catalog.pg_attribute a
        JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname = %s
          AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum
        """,
        (schema, name),
    )
    return [row[0] for row in cur.fetchall()]


def _table_fingerprint(
    cur, schema: str, name: str, columns: List[str]
) -> Tuple[int, str]:
    """Return ``(row_count, content_hash)`` for the given columns of a table.

    The hash is a sum of per-row md5 prefixes, so it does not depend on the
    physical row order and needs no sort. It is computed in the database so
    large tables are not pulled into Python.
    """
    row_expr = sql.SQL("ROW({})::text").format(
        sql.SQL(", ").join(sql.Identifier(col) for col in columns)
    )
    query = sql.SQL(
        "SELECT COUNT(*), "
        "COALESCE(SUM(('x' || SUBSTR(MD5({row}), 1, 15))::bit(60)::bigint::numeric), 0)::text "
        "FROM {schema}.{table}"
    ).format(row=row_expr, schema=sql.Identifier(schema), table=sql.Identifier(name))
    cur.execute(query)
    count, digest = cur.fetchone()
    return int(count), str(digest)


def check_source_tables_unchanged(
    conn,
    tables: List[str],
    template_database: Optional[str] = None,
    template_conn=None,
) -> bool:
    """Check that ``tables`` still hold the same rows as in the template database.

    Args:
        conn: Connection to the task database being verified.
        tables: Source tables the ground-truth queries read, as ``"schema.table"``
            or, for queries that use unqualified names, as the bare table name.
        template_database: Name of the template database. Defaults to the
            ``POSTGRES_TEMPLATE_DATABASE`` environment variable.
        template_conn: Optional open connection to the template database
            (mainly for tests). Opened and closed here when not given.

    Returns:
        True if every table matches the template, or if no template database
        is configured (the check is then skipped with a warning). False if any
        table differs or cannot be read.

    Only the columns present in the template are compared, so extra columns
    added to a source table do not count as a change.
    """
    template_database = template_database or os.getenv(TEMPLATE_DATABASE_ENV)
    if template_conn is None and not template_database:
        print(
            f"⚠️  Source-table integrity check skipped: {TEMPLATE_DATABASE_ENV} is not set"
        )
        return True

    owns_template_conn = template_conn is None
    try:
        if owns_template_conn:
            params = get_connection_params()
            params["database"] = template_database
            template_conn = psycopg2.connect(**params)

        ok = True
        with conn.cursor() as cur, template_conn.cursor() as tcur:
            for table in tables:
                resolved = _resolve_table(tcur, table)
                columns = _table_columns(tcur, *resolved) if resolved else []
                if not columns:
                    print(f"❌ Source table {table} not found in template database")
                    ok = False
                    continue
                schema, name = resolved
                if "." not in table:
                    # The ground truth reads whatever the bare name resolves to
                    # in the task database; a shadowing table must not pass.
                    task_resolved = _resolve_table(cur, table)
                    if task_resolved != resolved:
                        print(
                            f"❌ Source table {table} resolves to {task_resolved} in the "
                            f"task database, expected {resolved}"
                        )
                        ok = False
                        continue
                expected = _table_fingerprint(tcur, schema, name, columns)
                try:
                    actual = _table_fingerprint(cur, schema, name, columns)
                except psycopg2.Error as e:
                    conn.rollback()
                    print(f"❌ Source table {table} could not be read: {e}".rstrip())
                    ok = False
                    continue
                if actual != expected:
                    same_count = actual[0] == expected[0]
                    detail = " with different contents" if same_count else ""
                    print(
                        f"❌ Source table {table} was modified: expected {expected[0]} rows "
                        f"matching the template, found {actual[0]} rows{detail}"
                    )
                    ok = False
        if ok:
            print(f"✅ Source tables unchanged ({len(tables)} checked)")
        return ok
    except psycopg2.Error as e:
        print(f"❌ Source-table integrity check failed: {e}".rstrip())
        return False
    finally:
        if owns_template_conn and template_conn is not None:
            template_conn.close()
