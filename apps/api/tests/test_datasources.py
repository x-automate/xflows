"""Database and vector seams: configuration rules, and real statements when a database exists.

Set XFLOW_TEST_DATABASE_URL to run the statements against PostgreSQL. They use a
temporary schema and clean up after themselves. The vector tests also need pgvector.
"""

from __future__ import annotations

import datetime as dt
import decimal
import os
import unittest
import uuid
from unittest import mock

import httpx

from app import datasources
from app.datasources import (
    _coerce_parameter,
    _connect_args,
    _matches_filter,
    _quote_identifier,
    _schema_text,
    json_safe,
    run_database_request,
    run_vector_search,
)

TEST_DATABASE_URL = os.environ.get("XFLOW_TEST_DATABASE_URL")


class ConnectionConfigTests(unittest.TestCase):
    def test_no_database_configured_is_an_error_not_the_platform_database(self) -> None:
        """A run with no config used to read the platform's own tables, secrets included."""
        with self.assertRaisesRegex(ValueError, "set databaseUrl on the Configs tab"):
            _connect_args({})

    def test_only_postgres_is_accepted(self) -> None:
        with self.assertRaisesRegex(ValueError, "Only PostgreSQL"):
            _connect_args({"databaseUrl": "mysql://u:secret@h/db"})

    def test_separate_credentials_apply_on_top_of_the_url(self) -> None:
        """They used to be ignored whenever databaseUrl was set, which it always was."""
        args = _connect_args(
            {
                "databaseUrl": "postgresql://h:5432/x",
                "databaseUser": "reader",
                "databasePassword": "s3cret",
                "databaseName": "app",
                "databaseSslMode": "require",
            }
        )
        self.assertEqual(args["dsn"], "postgresql://h:5432/x")
        self.assertEqual((args["user"], args["password"], args["database"], args["ssl"]), ("reader", "s3cret", "app", "require"))

    def test_sslmode_in_the_url_wins(self) -> None:
        args = _connect_args({"databaseUrl": "postgresql://h/x?sslmode=disable", "databaseSslMode": "require"})
        self.assertNotIn("ssl", args)

    def test_the_node_can_name_another_database(self) -> None:
        args = _connect_args({"databaseUrl": "postgresql://h/x"}, "postgresql://other/y")
        self.assertEqual(args["dsn"], "postgresql://other/y")


class ValueConversionTests(unittest.TestCase):
    def test_json_safe(self) -> None:
        value = uuid.uuid4()
        self.assertEqual(json_safe(value), str(value))
        self.assertEqual(json_safe(dt.date(2026, 1, 2)), "2026-01-02")
        self.assertEqual(json_safe(dt.datetime(2026, 1, 2, 3, 4)), "2026-01-02T03:04:00")
        self.assertEqual(json_safe(dt.timedelta(seconds=5)), 5.0)
        self.assertEqual(json_safe(decimal.Decimal("1.5")), 1.5)
        self.assertEqual(json_safe(b"\x01"), "01")
        self.assertEqual(json_safe({"a": [decimal.Decimal("2")]}), {"a": [2.0]})

    def test_not_a_number_is_null_so_the_response_can_be_encoded(self) -> None:
        self.assertIsNone(json_safe(float("nan")))
        self.assertIsNone(json_safe(float("inf")))
        self.assertIsNone(json_safe(decimal.Decimal("NaN")))

    def test_parameters_take_the_columns_type(self) -> None:
        self.assertEqual(_coerce_parameter("5", "int4", 1), 5)
        self.assertEqual(_coerce_parameter("1.5", "float8", 1), 1.5)
        self.assertEqual(_coerce_parameter("1.5", "numeric", 1), decimal.Decimal("1.5"))
        self.assertIs(_coerce_parameter("true", "bool", 1), True)
        self.assertEqual(_coerce_parameter("2026-01-02", "date", 1), dt.date(2026, 1, 2))
        self.assertEqual(_coerce_parameter("2026-01-02T03:04:05Z", "timestamptz", 1).year, 2026)
        self.assertEqual(_coerce_parameter(5, "text", 1), "5")
        self.assertEqual(_coerce_parameter({"a": 1}, "jsonb", 1), '{"a": 1}')
        self.assertIsNone(_coerce_parameter(None, "int4", 1))

    def test_a_bad_parameter_names_its_position(self) -> None:
        with self.assertRaisesRegex(ValueError, r"Parameter \$2: 'x' is not a valid int4"):
            _coerce_parameter("x", "int4", 2)


class SchemaFilterTests(unittest.TestCase):
    def test_filter_forms(self) -> None:
        self.assertTrue(_matches_filter("public", "users", []))
        self.assertTrue(_matches_filter("public", "users", ["users"]))
        self.assertTrue(_matches_filter("public", "users", ["public.users"]))
        self.assertTrue(_matches_filter("public", "users", ["public.*"]))
        self.assertTrue(_matches_filter("public", "users", ["user%"]))
        self.assertTrue(_matches_filter("public", "users", ["orders", "users"]))
        self.assertFalse(_matches_filter("public", "users", ["orders"]))
        self.assertFalse(_matches_filter("sales", "users", ["public.users"]))

    def test_schema_text_is_compact(self) -> None:
        text = _schema_text(
            [
                {
                    "qualifiedName": "public.orders",
                    "type": "table",
                    "columns": [
                        {"name": "id", "type": "integer", "primaryKey": True},
                        {"name": "user_id", "type": "integer", "references": "public.users.id"},
                    ],
                }
            ]
        )
        self.assertEqual(text, "public.orders: id integer PK, user_id integer -> public.users.id")


class IdentifierTests(unittest.TestCase):
    def test_valid_identifiers_are_quoted(self) -> None:
        self.assertEqual(_quote_identifier("docs", "table"), '"docs"')
        self.assertEqual(_quote_identifier("public.docs", "table"), '"public"."docs"')

    def test_injection_is_refused(self) -> None:
        """Table and columns were put into the SQL as written."""
        for name in ('docs; DROP TABLE x', 'docs" --', "a b", "", "1abc", "a.b.c;d"):
            with self.assertRaises(ValueError, msg=name):
                _quote_identifier(name, "table")


class VectorRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_hostile_column_is_refused_before_anything_runs(self) -> None:
        with self.assertRaisesRegex(ValueError, "returnColumns"):
            await run_vector_search(
                {"table": "docs", "query": "q", "returnColumns": "id, (SELECT value FROM project_secrets)"}, {}
            )

    async def test_embedding_needs_a_model(self) -> None:
        with self.assertRaisesRegex(ValueError, "embeddingModel"):
            await run_vector_search({"table": "docs", "query": "q"}, {"databaseUrl": "postgresql://h/x"})

    async def test_embedding_falls_back_to_the_projects_litellm(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2]}]})

        transport = httpx.MockTransport(handler)
        real_client = httpx.AsyncClient

        def client(**kwargs):
            return real_client(transport=transport, **kwargs)

        with mock.patch.object(datasources.httpx, "AsyncClient", client):
            vector = await datasources._embed(
                "hello",
                {},
                {"embeddingModel": "m", "litellmBaseUrl": "http://lite:4000/v1/", "litellmApiKey": "k"},
            )
        self.assertEqual(vector, [0.1, 0.2])
        self.assertEqual(str(seen[0].url), "http://lite:4000/v1/embeddings")
        self.assertEqual(seen[0].headers["authorization"], "Bearer k")

    async def test_embedding_4xx_is_deterministic_and_5xx_is_not(self) -> None:
        real_client = httpx.AsyncClient
        for status, expected in ((400, ValueError), (503, RuntimeError)):
            transport = httpx.MockTransport(lambda _request, s=status: httpx.Response(s, text="no"))

            def client(transport=transport, **kwargs):
                return real_client(transport=transport, **kwargs)

            with mock.patch.object(datasources.httpx, "AsyncClient", client):
                with self.assertRaises(expected):
                    await datasources._embed("q", {}, {"embeddingModel": "m", "embeddingBaseUrl": "http://e"})


@unittest.skipUnless(TEST_DATABASE_URL, "set XFLOW_TEST_DATABASE_URL to run statements against PostgreSQL")
class RealDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        import asyncpg

        self.schema = f"xf_test_{uuid.uuid4().hex[:8]}"
        self.config = {"databaseUrl": TEST_DATABASE_URL}
        self.admin = await asyncpg.connect(TEST_DATABASE_URL)
        await self.admin.execute(
            f"""
            CREATE SCHEMA {self.schema};
            CREATE TABLE {self.schema}.orgs (id serial PRIMARY KEY, name text NOT NULL);
            CREATE TABLE {self.schema}.users (
                id serial PRIMARY KEY, org_id int REFERENCES {self.schema}.orgs(id), name text, meta jsonb, score numeric
            );
            CREATE VIEW {self.schema}.user_names AS SELECT name FROM {self.schema}.users;
            INSERT INTO {self.schema}.orgs (name) VALUES ('Acme');
            INSERT INTO {self.schema}.users (org_id, name, meta, score)
                SELECT 1, 'user' || g, '{{"n": 1}}', g FROM generate_series(1, 5) g;
            """
        )

    async def asyncTearDown(self) -> None:
        await self.admin.execute(f"DROP SCHEMA {self.schema} CASCADE")
        await self.admin.close()

    async def query(self, sql: str, **request) -> dict:
        return await run_database_request({"operation": "query", "sql": sql, **request}, self.config)

    async def test_rows_and_columns(self) -> None:
        result = await self.query(f"SELECT id, name FROM {self.schema}.users ORDER BY id LIMIT 2")
        self.assertEqual(result["columns"], ["id", "name"])
        self.assertEqual(result["rows"], [[1, "user1"], [2, "user2"]])
        self.assertFalse(result["truncated"])

    async def test_empty_results_still_name_columns(self) -> None:
        """They used to come back empty, so a prompt could not tell the shape."""
        result = await self.query(f"SELECT id, name FROM {self.schema}.users WHERE false")
        self.assertEqual(result["columns"], ["id", "name"])
        self.assertEqual(result["rows"], [])

    async def test_max_rows_truncates_without_fetching_everything(self) -> None:
        result = await self.query(f"SELECT id FROM {self.schema}.users ORDER BY id", maxRows=2)
        self.assertEqual(result["rowCount"], 2)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["truncatedBy"], "maxRows")

    async def test_large_results_are_cut_at_a_byte_limit(self) -> None:
        with mock.patch.object(datasources, "MAX_RESULT_BYTES", 30):
            result = await self.query(f"SELECT name FROM {self.schema}.users ORDER BY id")
        self.assertTrue(result["truncated"])
        self.assertEqual(result["truncatedBy"], "size")
        self.assertLess(result["rowCount"], 5)

    async def test_parameters_are_bound_and_typed(self) -> None:
        result = await self.query(
            f"SELECT name FROM {self.schema}.users WHERE id = $1 AND name = $2", parameters=["2", "user2"]
        )
        self.assertEqual(result["rows"], [["user2"]])

    async def test_injection_through_a_parameter_finds_nothing(self) -> None:
        result = await self.query(f"SELECT name FROM {self.schema}.users WHERE name = $1", parameters=["x' OR '1'='1"])
        self.assertEqual(result["rows"], [])

    async def test_wrong_parameter_count_is_clear(self) -> None:
        with self.assertRaisesRegex(ValueError, "takes 1 parameter"):
            await self.query(f"SELECT name FROM {self.schema}.users WHERE id = $1")

    async def test_read_only_is_enforced_by_the_database(self) -> None:
        for sql in (
            f"WITH d AS (DELETE FROM {self.schema}.users RETURNING 1) SELECT * FROM d",
            f"EXPLAIN ANALYZE DELETE FROM {self.schema}.users",
            f"SELECT set_config('x.y', 'z', false), (SELECT count(*) FROM {self.schema}.users)",
        ):
            try:
                await self.query(sql)
            except ValueError as error:
                self.assertIn("read-only", str(error))
        self.assertEqual(await self.admin.fetchval(f"SELECT count(*) FROM {self.schema}.users"), 5)

    async def test_two_statements_are_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "Database error"):
            await self.query(f"SELECT 1; DELETE FROM {self.schema}.users")
        self.assertEqual(await self.admin.fetchval(f"SELECT count(*) FROM {self.schema}.users"), 5)

    async def test_writes_need_read_only_off_and_then_commit(self) -> None:
        result = await self.query(f"DELETE FROM {self.schema}.users WHERE id = 1", readOnly=False)
        self.assertEqual(result["status"], "DELETE 1")
        self.assertEqual(await self.admin.fetchval(f"SELECT count(*) FROM {self.schema}.users"), 4)

    async def test_bad_sql_is_deterministic_with_postgres_message(self) -> None:
        with self.assertRaisesRegex(ValueError, 'column "nope" does not exist'):
            await self.query(f"SELECT nope FROM {self.schema}.users")

    async def test_timeout_is_enforced(self) -> None:
        with self.assertRaisesRegex(ValueError, "exceeded its timeout"):
            await self.query("SELECT pg_sleep(5)", timeoutS=0.2)

    async def test_values_are_json_safe(self) -> None:
        result = await self.query(f"SELECT score, meta, 'NaN'::float8 FROM {self.schema}.users ORDER BY id LIMIT 1")
        self.assertEqual(result["rows"][0][0], 1.0)
        self.assertEqual(result["rows"][0][1], {"n": 1}, "a json column is a value, not text")
        self.assertIsNone(result["rows"][0][2])

    async def test_a_database_error_states_its_hint_once(self) -> None:
        with self.assertRaises(ValueError) as caught:
            await self.query(f"SELECT nam FROM {self.schema}.users")
        self.assertEqual(str(caught.exception).lower().count("perhaps you meant"), 1)

    async def test_schema_reports_keys_views_and_kinds(self) -> None:
        result = await run_database_request({"operation": "schema", "schemaFilter": f"{self.schema}.*"}, self.config)
        tables = {table["name"]: table for table in result["tables"]}
        self.assertEqual(set(tables), {"orgs", "users", "user_names"})
        self.assertEqual(tables["user_names"]["type"], "view")
        columns = {column["name"]: column for column in tables["users"]["columns"]}
        self.assertTrue(columns["id"]["primaryKey"])
        self.assertEqual(columns["org_id"]["references"], f"{self.schema}.orgs.id")
        self.assertEqual(columns["meta"]["kind"], "json")
        self.assertIn(f"{self.schema}.users: id integer PK", result["text"])

    async def test_schema_filter_by_table_name(self) -> None:
        result = await run_database_request({"operation": "schema", "schemaFilter": f"{self.schema}.orgs"}, self.config)
        self.assertEqual([table["name"] for table in result["tables"]], ["orgs"])

    async def test_list_tables(self) -> None:
        result = await run_database_request({"operation": "list_tables", "schemaFilter": f"{self.schema}.*"}, self.config)
        self.assertEqual({table["name"] for table in result["tables"]}, {"orgs", "users", "user_names"})

    async def test_a_password_in_the_url_does_not_reach_the_error(self) -> None:
        dsn = "postgresql://user:hunter2@127.0.0.1:1/x"
        with self.assertRaises(RuntimeError) as caught:
            await run_database_request({"operation": "list_tables"}, {"databaseUrl": dsn})
        self.assertNotIn("hunter2", str(caught.exception))


@unittest.skipUnless(TEST_DATABASE_URL, "set XFLOW_TEST_DATABASE_URL to run statements against PostgreSQL")
class RealVectorTests(unittest.IsolatedAsyncioTestCase):
    """Needs the pgvector extension; skipped on a plain PostgreSQL."""

    async def asyncSetUp(self) -> None:
        import asyncpg

        self.admin = await asyncpg.connect(TEST_DATABASE_URL)
        try:
            await self.admin.execute("CREATE EXTENSION IF NOT EXISTS vector")
        except asyncpg.PostgresError as error:
            await self.admin.close()
            self.skipTest(f"pgvector is not available: {error}")
        self.table = f"xf_vec_{uuid.uuid4().hex[:8]}"
        await self.admin.execute(
            f"""
            CREATE TABLE {self.table} (id int PRIMARY KEY, content text, embedding vector(3), metadata jsonb);
            INSERT INTO {self.table} VALUES
                (1, 'closest', '[1, 0, 0]', '{{"lang": "en"}}'),
                (2, 'middle', '[1, 1, 0]', '{{"lang": "ar"}}'),
                (3, 'opposite', '[-1, 0, 0]', '{{"lang": "en"}}');
            """
        )
        self.config = {"databaseUrl": TEST_DATABASE_URL, "embeddingModel": "m"}
        self.patcher = mock.patch.object(datasources, "_embed", mock.AsyncMock(return_value=[1.0, 0.0, 0.0]))
        self.patcher.start()

    async def asyncTearDown(self) -> None:
        self.patcher.stop()
        await self.admin.execute(f"DROP TABLE {self.table}")
        await self.admin.close()

    async def search(self, **request):
        return await run_vector_search({"table": self.table, "query": "q", "minScore": -100, **request}, self.config)

    async def test_results_rank_best_first_with_the_highest_score(self) -> None:
        """Scores were raw distances, so minScore dropped the best matches and kept the worst."""
        for metric in ("cosine", "euclidean", "dot"):
            result = await self.search(metric=metric)
            self.assertEqual([row["content"] for row in result["results"]], ["closest", "middle", "opposite"], metric)
            scores = [row["score"] for row in result["results"]]
            self.assertEqual(scores, sorted(scores, reverse=True), metric)

    async def test_cosine_scores_read_as_similarity(self) -> None:
        result = await self.search()
        self.assertAlmostEqual(result["results"][0]["score"], 1.0, places=5)
        self.assertAlmostEqual(result["results"][2]["score"], -1.0, places=5)

    async def test_min_score_zero_does_not_filter(self) -> None:
        result = await run_vector_search({"table": self.table, "query": "q", "minScore": 0}, self.config)
        self.assertEqual(result["count"], 3)

    async def test_metadata_is_returned_as_a_value(self) -> None:
        result = await self.search()
        self.assertEqual(result["results"][0]["metadata"], {"lang": "en"})

    async def test_min_score_keeps_the_close_matches(self) -> None:
        result = await self.search(minScore=0.5)
        self.assertEqual([row["content"] for row in result["results"]], ["closest", "middle"])

    async def test_metadata_filter_is_applied(self) -> None:
        result = await self.search(filter={"lang": "ar"})
        self.assertEqual([row["content"] for row in result["results"]], ["middle"])

    async def test_a_quote_in_the_filter_cannot_escape(self) -> None:
        result = await self.search(filter={"lang": "x' OR '1'='1"})
        self.assertEqual(result["results"], [])

    async def test_top_k_limits(self) -> None:
        self.assertEqual((await self.search(topK=1))["count"], 1)

    async def test_custom_column_names(self) -> None:
        await self.admin.execute(f"ALTER TABLE {self.table} RENAME COLUMN embedding TO vec")
        await self.admin.execute(f"ALTER TABLE {self.table} RENAME COLUMN metadata TO attrs")
        result = await self.search(embeddingColumn="vec", metadataColumn="attrs", returnColumns="id, content", filter={"lang": "en"})
        self.assertEqual([row["id"] for row in result["results"]], [1, 3])

    async def test_a_column_that_does_not_exist_is_clear(self) -> None:
        with self.assertRaisesRegex(ValueError, 'column "nope" does not exist'):
            await self.search(returnColumns="nope")

    async def test_schema_reports_a_vector_table(self) -> None:
        """information_schema calls the column USER-DEFINED, so this was never detected."""
        result = await run_database_request({"operation": "schema", "schemaFilter": self.table}, self.config)
        table = result["tables"][0]
        self.assertEqual(table["tableType"], "vector")
        column = next(c for c in table["columns"] if c["name"] == "embedding")
        self.assertEqual((column["kind"], column["type"]), ("vector", "vector"))


if __name__ == "__main__":
    unittest.main()
