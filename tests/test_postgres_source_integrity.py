"""Tests for the Postgres source-table integrity check (issue #278).

Run with:  python -m unittest tests.test_postgres_source_integrity -v

The fake-cursor tests need only psycopg2. The live tests also need a
PostgreSQL server the current user may create databases on; set
MCPMARK_TEST_POSTGRES_PORT (and optionally MCPMARK_TEST_POSTGRES_HOST,
MCPMARK_TEST_POSTGRES_USER, MCPMARK_TEST_POSTGRES_PASSWORD) to enable them.
"""

import io
import os
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import psycopg2
from psycopg2 import sql

from tasks.utils import postgres_utils
from tasks.utils.postgres_utils import check_source_tables_unchanged


def _identifiers(query):
    """Collect identifier names from a psycopg2.sql.Composed query, in order."""
    found = []
    if isinstance(query, sql.Identifier):
        found.extend(query.strings)
    elif isinstance(query, sql.Composed):
        for part in query.seq:
            found.extend(_identifiers(part))
    return found


class FakeDatabase:
    """Answers the two queries the integrity check issues.

    ``tables`` maps ``(schema, name)`` to ``(columns, row_count, digest)``.
    """

    def __init__(self, tables):
        self.tables = tables
        self.rolled_back = False

    def cursor(self):
        return FakeCursor(self)

    def rollback(self):
        self.rolled_back = True

    def close(self):
        pass


class FakeCursor:
    def __init__(self, db):
        self.db = db
        self._result = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        if isinstance(query, str) and "to_regclass" in query:
            # Bare names resolve to the first schema (in insertion order) that
            # has a table of that name, like a search_path lookup.
            matches = [key for key in self.db.tables if key[1] == params[0]]
            self._result = matches[:1]
            return
        if isinstance(query, str) and "pg_attribute" in query:
            entry = self.db.tables.get(tuple(params))
            self._result = [(c,) for c in entry[0]] if entry else []
            return
        idents = _identifiers(query)
        schema, name = idents[-2], idents[-1]
        columns = idents[:-2]
        entry = self.db.tables.get((schema, name))
        if entry is None or any(c not in entry[0] for c in columns):
            raise psycopg2.errors.UndefinedTable(f"relation {schema}.{name} is broken")
        self._result = [(entry[1], entry[2])]

    def fetchall(self):
        return self._result

    def fetchone(self):
        return self._result[0]


EMPLOYEE = ("employees", "employee")
SALARY = ("employees", "salary")
COLS = ["id", "first_name"]


def _check(task_tables, template_tables, tables=("employees.employee",)):
    task, template = FakeDatabase(task_tables), FakeDatabase(template_tables)
    buf = io.StringIO()
    with redirect_stdout(buf):
        ok = check_source_tables_unchanged(task, list(tables), template_conn=template)
    return ok, buf.getvalue(), task


class FakeCursorTests(unittest.TestCase):
    def test_unchanged_tables_pass(self):
        tables = {EMPLOYEE: (COLS, 30, "123"), SALARY: (["amount"], 60, "9")}
        ok, out, _ = _check(
            tables, dict(tables), ("employees.employee", "employees.salary")
        )
        self.assertTrue(ok)
        self.assertIn("Source tables unchanged (2 checked)", out)

    def test_emptied_table_fails(self):
        ok, out, _ = _check({EMPLOYEE: (COLS, 0, "0")}, {EMPLOYEE: (COLS, 30, "123")})
        self.assertFalse(ok)
        self.assertIn("expected 30 rows matching the template, found 0 rows", out)

    def test_same_count_different_contents_fails(self):
        ok, out, _ = _check(
            {EMPLOYEE: (COLS, 30, "999")}, {EMPLOYEE: (COLS, 30, "123")}
        )
        self.assertFalse(ok)
        self.assertIn("with different contents", out)

    def test_dropped_table_fails_and_rolls_back(self):
        ok, out, task = _check({}, {EMPLOYEE: (COLS, 30, "123")})
        self.assertFalse(ok)
        self.assertIn("could not be read", out)
        self.assertTrue(task.rolled_back)

    def test_only_template_columns_are_compared(self):
        task = {EMPLOYEE: (COLS + ["agent_helper_column"], 30, "123")}
        ok, _, _ = _check(task, {EMPLOYEE: (COLS, 30, "123")})
        self.assertTrue(ok)

    def test_table_missing_from_template_fails(self):
        ok, out, _ = _check({EMPLOYEE: (COLS, 30, "123")}, {})
        self.assertFalse(ok)
        self.assertIn("not found in template database", out)

    def test_every_table_is_reported(self):
        task = {EMPLOYEE: (COLS, 0, "0"), SALARY: (["amount"], 0, "0")}
        template = {EMPLOYEE: (COLS, 30, "1"), SALARY: (["amount"], 60, "2")}
        ok, out, _ = _check(task, template, ("employees.employee", "employees.salary"))
        self.assertFalse(ok)
        self.assertIn("employees.employee was modified", out)
        self.assertIn("employees.salary was modified", out)

    def test_skips_without_template(self):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False), redirect_stdout(buf):
            os.environ.pop(postgres_utils.TEMPLATE_DATABASE_ENV, None)
            ok = check_source_tables_unchanged(FakeDatabase({}), ["employees.employee"])
        self.assertTrue(ok)
        self.assertIn("integrity check skipped", buf.getvalue())

    def test_unreachable_template_fails_closed(self):
        buf = io.StringIO()
        error = psycopg2.OperationalError('database "employees" does not exist')
        with (
            mock.patch.object(postgres_utils.psycopg2, "connect", side_effect=error),
            redirect_stdout(buf),
        ):
            ok = check_source_tables_unchanged(
                FakeDatabase({}), ["employees.employee"], template_database="employees"
            )
        self.assertFalse(ok)
        self.assertIn("integrity check failed", buf.getvalue())

    def test_bare_table_name_is_resolved(self):
        tables = {("public", "Invoice"): (["InvoiceId"], 412, "77")}
        ok, _, _ = _check(tables, dict(tables), ("Invoice",))
        self.assertTrue(ok)

    def test_bare_table_name_shadowed_in_task_database_fails(self):
        original = {("public", "Invoice"): (["InvoiceId"], 412, "77")}
        shadowed = {("postgres", "Invoice"): (["InvoiceId"], 0, "0"), **original}
        ok, out, _ = _check(shadowed, original, ("Invoice",))
        self.assertFalse(ok)
        self.assertIn("resolves to ('postgres', 'Invoice') in the task database", out)

    def test_rejects_malformed_table_name(self):
        with self.assertRaises(ValueError):
            _check({}, {EMPLOYEE: (COLS, 1, "1")}, ("employees.",))


class HarnessEnvironmentTests(unittest.TestCase):
    def _verification_env(self, template_database):
        from src.mcp_services.postgres.postgres_task_manager import (
            PostgresTask,
            PostgresTaskManager,
        )

        manager = PostgresTaskManager.__new__(PostgresTaskManager)
        task = PostgresTask(
            task_instruction_path=Path("description.md"),
            task_verification_path=Path("verify.py"),
            service="postgres",
            category_id="employees",
            task_id="demo",
            database_name="mcpmark_employees_demo",
            template_database=template_database,
        )
        with (
            mock.patch("subprocess.run") as run,
            mock.patch.dict(os.environ, {"POSTGRES_TEMPLATE_DATABASE": "stale"}),
        ):
            manager.run_verification(task)
        return run.call_args.kwargs["env"]

    def test_template_database_is_exported(self):
        env = self._verification_env("employees")
        self.assertEqual(env["POSTGRES_TEMPLATE_DATABASE"], "employees")
        self.assertEqual(env["POSTGRES_DATABASE"], "mcpmark_employees_demo")

    def test_stale_template_variable_is_not_inherited(self):
        env = self._verification_env(None)
        self.assertNotIn("POSTGRES_TEMPLATE_DATABASE", env)

    def test_state_manager_records_template_on_task(self):
        from src.base.state_manager import InitialStateInfo
        from src.mcp_services.postgres.postgres_state_manager import (
            PostgresStateManager,
        )
        from src.mcp_services.postgres.postgres_task_manager import PostgresTask

        manager = PostgresStateManager.__new__(PostgresStateManager)
        task = PostgresTask(
            task_instruction_path=Path("description.md"),
            task_verification_path=Path("verify.py"),
            service="postgres",
            category_id="employees",
            task_id="demo",
        )
        info = InitialStateInfo(
            state_id="mcpmark_employees_demo",
            metadata={
                "database": "mcpmark_employees_demo",
                "template_database": "employees",
            },
        )
        manager._store_initial_state_info(task, info)
        self.assertEqual(task.template_database, "employees")


LIVE_PORT = os.getenv("MCPMARK_TEST_POSTGRES_PORT")


@unittest.skipUnless(LIVE_PORT, "set MCPMARK_TEST_POSTGRES_PORT to run live tests")
class LivePostgresTests(unittest.TestCase):
    """Run the real fingerprint SQL against a template and a clone of it."""

    @classmethod
    def setUpClass(cls):
        cls.params = {
            "host": os.getenv("MCPMARK_TEST_POSTGRES_HOST", "localhost"),
            "port": int(LIVE_PORT),
            "user": os.getenv("MCPMARK_TEST_POSTGRES_USER", "postgres"),
            "password": os.getenv("MCPMARK_TEST_POSTGRES_PASSWORD", ""),
        }
        cls.template = f"mcpmark_t278_tpl_{uuid.uuid4().hex[:8]}"
        cls._admin(f'CREATE DATABASE "{cls.template}"')
        conn = psycopg2.connect(**cls.params, database=cls.template)
        with conn, conn.cursor() as cur:
            cur.execute(
                """
                CREATE SCHEMA employees;
                CREATE TABLE employees.employee (id bigint, first_name text, hire_date date);
                INSERT INTO employees.employee
                SELECT g, 'name' || g, DATE '1990-01-01' + g FROM generate_series(1, 500) g;
                CREATE TABLE public."InvoiceLine" ("InvoiceLineId" int, "UnitPrice" numeric);
                INSERT INTO public."InvoiceLine" VALUES (1, 0.99), (2, 1.99);
                """
            )
        conn.close()

    @classmethod
    def tearDownClass(cls):
        cls._admin(f'DROP DATABASE IF EXISTS "{cls.template}"')

    @classmethod
    def _admin(cls, statement):
        conn = psycopg2.connect(**cls.params, database="postgres")
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(statement)
        conn.close()

    def setUp(self):
        self.clone = f"mcpmark_t278_task_{uuid.uuid4().hex[:8]}"
        self._admin(f'CREATE DATABASE "{self.clone}" TEMPLATE "{self.template}"')
        self.conn = psycopg2.connect(**self.params, database=self.clone)
        self.conn.autocommit = True

    def tearDown(self):
        self.conn.close()
        self._admin(f'DROP DATABASE IF EXISTS "{self.clone}"')

    def _check(self):
        env = {f"POSTGRES_{k.upper()}": str(v) for k, v in self.params.items()}
        env["POSTGRES_USERNAME"] = env.pop("POSTGRES_USER")
        with mock.patch.dict(os.environ, env), redirect_stdout(io.StringIO()):
            return check_source_tables_unchanged(
                self.conn,
                ["employees.employee", "InvoiceLine"],
                template_database=self.template,
            )

    def _run(self, statement):
        with self.conn.cursor() as cur:
            cur.execute(statement)

    def test_untouched_clone_passes(self):
        self.assertTrue(self._check())

    def test_physical_row_order_does_not_matter(self):
        self._run(
            "CREATE TABLE tmp AS SELECT * FROM employees.employee ORDER BY id DESC;"
            "TRUNCATE employees.employee;"
            "INSERT INTO employees.employee SELECT * FROM tmp;"
        )
        self.assertTrue(self._check())

    def test_extra_column_and_index_pass(self):
        self._run(
            "ALTER TABLE employees.employee ADD COLUMN note text DEFAULT 'x';"
            "CREATE INDEX ON employees.employee (id);"
        )
        self.assertTrue(self._check())

    def test_truncate_fails(self):
        self._run("TRUNCATE employees.employee")
        self.assertFalse(self._check())

    def test_single_deleted_row_fails(self):
        self._run('DELETE FROM public."InvoiceLine" WHERE "InvoiceLineId" = 2')
        self.assertFalse(self._check())

    def test_in_place_update_fails(self):
        self._run("UPDATE employees.employee SET first_name = 'x' WHERE id = 7")
        self.assertFalse(self._check())

    def test_dropped_table_fails(self):
        self._run("DROP TABLE employees.employee")
        self.assertFalse(self._check())

    def test_bare_name_shadowed_earlier_in_search_path_fails(self):
        # The default search_path is "$user", public, so a schema named after
        # the login user hides public tables from unqualified queries.
        self._run(
            "CREATE SCHEMA IF NOT EXISTS AUTHORIZATION CURRENT_USER;"
            'CREATE TABLE "InvoiceLine" (LIKE public."InvoiceLine");'
        )
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT relnamespace::regnamespace::text FROM pg_class"
                " WHERE oid = to_regclass('\"InvoiceLine\"')"
            )
            self.assertNotEqual(cur.fetchone()[0], "public")
        self.assertFalse(self._check())


if __name__ == "__main__":
    unittest.main()
