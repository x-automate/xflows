"""Reading a project's own database: the DatabaseQuery and VectorSearch seams.

Each run connects to the database its project configures, never to the
platform's: ``databaseUrl`` is required. Reads run in a read-only transaction,
so the database itself enforces ``readOnly`` however the SQL was written.
PostgreSQL only, through asyncpg.

A ``ValueError`` here is deterministic (bad SQL, bad config) and is not retried;
anything else (connection lost, service down) is.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import decimal
import fnmatch
import json
import math
import re
import uuid
from typing import Any

import httpx

try:
    import asyncpg
except Exception:  # pragma: no cover - the memory-mode API can run without it
    asyncpg = None  # type: ignore[assignment]

from .config import settings

CONNECT_TIMEOUT_S = 10.0
# Results pass through workflow payloads and prompts; Temporal rejects over 2 MB.
MAX_RESULT_BYTES = 1_000_000

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_DSN_CREDENTIALS_RE = re.compile(r"://[^@/\s]*@")
_VECTOR_OPERATORS = {"cosine": "<=>", "euclidean": "<->", "dot": "<#>"}
# pgvector returns distances; every metric here is reported as "higher is closer".
_VECTOR_SCORES = {
    "cosine": "1 - ({column} <=> $1::text::vector)",
    "euclidean": "1 / (1 + ({column} <-> $1::text::vector))",
    "dot": "-({column} <#> $1::text::vector)",
}

_SCHEMA_SQL = """
SELECT c.table_schema, c.table_name, t.table_type, c.column_name, c.data_type, c.udt_name, c.is_nullable
FROM information_schema.columns c
JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name
WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema')
ORDER BY c.table_schema, c.table_name, c.ordinal_position
"""
_KEYS_SQL = """
SELECT con.contype::text AS kind, ns.nspname AS table_schema, cl.relname AS table_name,
       att.attname AS column_name, fns.nspname AS foreign_schema, fcl.relname AS foreign_table,
       fatt.attname AS foreign_column
FROM pg_constraint con
JOIN pg_class cl ON cl.oid = con.conrelid
JOIN pg_namespace ns ON ns.oid = cl.relnamespace
JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
JOIN pg_attribute att ON att.attrelid = con.conrelid AND att.attnum = k.attnum
LEFT JOIN pg_class fcl ON fcl.oid = con.confrelid
LEFT JOIN pg_namespace fns ON fns.oid = fcl.relnamespace
LEFT JOIN LATERAL unnest(con.confkey) WITH ORDINALITY AS fk(attnum, ord) ON fk.ord = k.ord
LEFT JOIN pg_attribute fatt ON fatt.attrelid = con.confrelid AND fatt.attnum = fk.attnum
WHERE con.contype IN ('p', 'f') AND ns.nspname NOT IN ('pg_catalog', 'information_schema')
"""
_TABLES_SQL = """
SELECT table_schema, table_name, table_type FROM information_schema.tables
WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
ORDER BY table_schema, table_name
"""


def json_safe(value: Any) -> Any:
    """A database value as JSON: UUID, dates, Decimal and bytes become primitives."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, (uuid.UUID, dt.date, dt.time)):
        return value.isoformat() if not isinstance(value, uuid.UUID) else str(value)
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, decimal.Decimal):
        return float(value) if value.is_finite() else None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return str(value)


def _scrub(message: Any) -> str:
    return _DSN_CREDENTIALS_RE.sub("://***@", str(message))


def _connect_args(runtime_config: dict[str, Any], override: str = "") -> dict[str, Any]:
    dsn = (override or str(runtime_config.get("databaseUrl") or "")).strip()
    if not dsn:
        raise ValueError(
            "No database is configured for this project: set databaseUrl on the Configs tab, "
            "for example postgresql://host:5432/name"
        )
    if not dsn.startswith(("postgresql://", "postgres://")):
        raise ValueError(f"Only PostgreSQL databases are supported, got {_scrub(dsn.split('://')[0])!r}")
    args: dict[str, Any] = {"dsn": dsn, "timeout": CONNECT_TIMEOUT_S}
    for config_key, argument in (
        ("databaseUser", "user"),
        ("databasePassword", "password"),
        ("databaseName", "database"),
    ):
        value = str(runtime_config.get(config_key) or "").strip()
        if value:
            args[argument] = value
    ssl_mode = str(runtime_config.get("databaseSslMode") or "").strip().lower()
    if ssl_mode and "sslmode=" not in dsn:
        args["ssl"] = ssl_mode
    return args


def _translate_error(error: Exception) -> Exception:
    """Which failures a retry can fix, and a message that names the real cause."""
    connection_failures = (asyncpg.PostgresConnectionError, asyncpg.TooManyConnectionsError)
    if isinstance(error, connection_failures) or isinstance(error, (OSError, asyncio.TimeoutError)):
        return RuntimeError(f"Could not reach the database: {_scrub(error) or type(error).__name__}")
    if isinstance(error, asyncpg.QueryCanceledError):
        return ValueError("The query exceeded its timeout (timeoutS) and was cancelled")
    if isinstance(error, asyncpg.PostgresError):
        message = getattr(error, "message", None) or str(error)
        hint = f" Hint: {error.hint}" if getattr(error, "hint", None) else ""
        return ValueError(f"Database error: {_scrub(message)}.{hint}")
    return error


async def _connect(runtime_config: dict[str, Any], override: str = "") -> Any:
    if asyncpg is None:
        raise RuntimeError("asyncpg is not installed in this service")
    args = _connect_args(runtime_config, override)
    try:
        return await asyncpg.connect(**args)
    except Exception as error:
        raise _translate_error(error) from error


_INT_TYPES = {"int2", "int4", "int8", "oid"}
_FLOAT_TYPES = {"float4", "float8"}
_JSON_TYPES = {"json", "jsonb"}
_TEXT_TYPES = {"text", "varchar", "bpchar", "name", "uuid"}


def _coerce_parameter(value: Any, type_name: str, position: int) -> Any:
    """Bind parameters arrive from templates as text; asyncpg needs the column's type."""
    if value is None:
        return None
    try:
        if type_name in _INT_TYPES:
            return int(value)
        if type_name in _FLOAT_TYPES:
            return float(value)
        if type_name == "numeric":
            return decimal.Decimal(str(value))
        if type_name == "bool":
            return value if isinstance(value, bool) else str(value).strip().lower() in {"true", "1", "yes", "on"}
        if type_name == "date":
            return dt.date.fromisoformat(str(value)[:10])
        if type_name in {"timestamp", "timestamptz"}:
            parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return parsed.replace(tzinfo=None) if type_name == "timestamp" else parsed
        if type_name in _JSON_TYPES:
            return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        if type_name in _TEXT_TYPES:
            return value if isinstance(value, str) else str(value)
    except (TypeError, ValueError, decimal.InvalidOperation) as error:
        raise ValueError(f"Parameter ${position}: {value!r} is not a valid {type_name}") from error
    return value


async def _run_statement(
    conn: Any,
    sql: str,
    parameters: list[Any],
    *,
    max_rows: int,
    timeout_s: float,
    read_only: bool,
) -> dict[str, Any]:
    async with conn.transaction(readonly=read_only):
        await conn.execute(f"SET LOCAL statement_timeout = {int(timeout_s * 1000)}")
        statement = await conn.prepare(sql)
        declared = statement.get_parameters()
        if len(parameters) != len(declared):
            raise ValueError(f"The SQL takes {len(declared)} parameter(s), {len(parameters)} were given")
        args = [
            _coerce_parameter(value, kind.name, index)
            for index, (value, kind) in enumerate(zip(parameters, declared), 1)
        ]
        attributes = statement.get_attributes()
        if not attributes:
            await statement.fetch(*args)
            return {"columns": [], "rows": [], "rowCount": 0, "truncated": False, "status": statement.get_statusmsg()}
        cursor = await statement.cursor(*args)
        records = await cursor.fetch(max_rows + 1)

    truncated = len(records) > max_rows
    truncated_by = "maxRows" if truncated else None
    rows: list[list[Any]] = []
    size = 0
    # asyncpg returns json columns as text; a prompt or template wants the value.
    json_columns = {index for index, attribute in enumerate(attributes) if attribute.type.name in _JSON_TYPES}
    for record in records[:max_rows]:
        row = [
            json.loads(value) if index in json_columns and isinstance(value, str) else json_safe(value)
            for index, value in enumerate(record.values())
        ]
        size += len(json.dumps(row, ensure_ascii=False))
        if size > MAX_RESULT_BYTES:
            truncated, truncated_by = True, "size"
            break
        rows.append(row)
    result: dict[str, Any] = {
        "columns": [attribute.name for attribute in attributes],
        "rows": rows,
        "rowCount": len(rows),
        "truncated": truncated,
    }
    if truncated_by:
        result["truncatedBy"] = truncated_by
    return result


def _matches_filter(schema: str, table: str, patterns: list[str]) -> bool:
    """``users``, ``public.users``, ``public.*`` and ``user%`` all select tables."""
    if not patterns:
        return True
    qualified = f"{schema}.{table}"
    for pattern in patterns:
        glob = pattern.replace("%", "*")
        if fnmatch.fnmatchcase(table, glob) or fnmatch.fnmatchcase(qualified, glob):
            return True
    return False


def _column_kind(udt_name: str) -> str:
    if udt_name == "vector":
        return "vector"
    return "json" if udt_name in _JSON_TYPES else "scalar"


async def _describe_schema(conn: Any, schema_filter: str) -> dict[str, Any]:
    patterns = [part.strip() for part in schema_filter.split(",") if part.strip()]
    tables: dict[tuple[str, str], dict[str, Any]] = {}
    for row in await conn.fetch(_SCHEMA_SQL):
        schema, name = row["table_schema"], row["table_name"]
        if not _matches_filter(schema, name, patterns):
            continue
        table = tables.setdefault(
            (schema, name),
            {
                "schema": schema,
                "name": name,
                "qualifiedName": f"{schema}.{name}",
                "type": "view" if row["table_type"] == "VIEW" else "table",
                "tableType": "relational",
                "columns": [],
            },
        )
        kind = _column_kind(row["udt_name"])
        if kind == "vector":
            table["tableType"] = "vector"
        table["columns"].append(
            {
                "name": row["column_name"],
                # information_schema calls a pgvector column USER-DEFINED; udt_name names it.
                "type": row["udt_name"] if row["data_type"] == "USER-DEFINED" else row["data_type"],
                "nullable": row["is_nullable"] == "YES",
                "kind": kind,
            }
        )
    for row in await conn.fetch(_KEYS_SQL):
        table = tables.get((row["table_schema"], row["table_name"]))
        column = next((c for c in table["columns"] if c["name"] == row["column_name"]), None) if table else None
        if column is None:
            continue
        if row["kind"] == "p":
            column["primaryKey"] = True
        elif row["foreign_table"]:
            column["references"] = f"{row['foreign_schema']}.{row['foreign_table']}.{row['foreign_column']}"
    listed = list(tables.values())
    return {"tables": listed, "rowCount": len(listed), "text": _schema_text(listed)}


def _schema_text(tables: list[dict[str, Any]]) -> str:
    """The schema as a short text for a prompt: one line per table."""
    lines = []
    for table in tables:
        columns = []
        for column in table["columns"]:
            part = f"{column['name']} {column['type']}"
            if column.get("primaryKey"):
                part += " PK"
            if column.get("references"):
                part += f" -> {column['references']}"
            columns.append(part)
        suffix = " (view)" if table["type"] == "view" else ""
        lines.append(f"{table['qualifiedName']}{suffix}: {', '.join(columns)}")
    return "\n".join(lines)


async def _list_tables(conn: Any, schema_filter: str) -> dict[str, Any]:
    patterns = [part.strip() for part in schema_filter.split(",") if part.strip()]
    tables = [
        {
            "schema": row["table_schema"],
            "name": row["table_name"],
            "qualifiedName": f"{row['table_schema']}.{row['table_name']}",
            "type": "view" if row["table_type"] == "VIEW" else "table",
        }
        for row in await conn.fetch(_TABLES_SQL)
        if _matches_filter(row["table_schema"], row["table_name"], patterns)
    ]
    text = "\n".join(table["qualifiedName"] for table in tables)
    return {"tables": tables, "rowCount": len(tables), "text": text}


async def run_database_request(request: dict[str, Any], runtime_config: dict[str, Any]) -> dict[str, Any]:
    operation = str(request.get("operation") or "query").lower()
    timeout_s = float(request.get("timeoutS") or 30)
    conn = await _connect(runtime_config, str(request.get("connection") or ""))
    try:
        if operation == "query":
            sql = str(request.get("sql") or "").strip()
            if not sql:
                raise ValueError("DatabaseQuery requires sql")
            return await _run_statement(
                conn,
                sql,
                list(request.get("parameters") or []),
                max_rows=int(request.get("maxRows") or 1000),
                timeout_s=timeout_s,
                read_only=bool(request.get("readOnly", True)),
            )
        schema_filter = str(request.get("schemaFilter") or "")
        if operation == "schema":
            return await _describe_schema(conn, schema_filter)
        if operation == "list_tables":
            return await _list_tables(conn, schema_filter)
        raise ValueError(f"Unknown database operation {operation!r}")
    except ValueError:
        raise
    except Exception as error:
        raise _translate_error(error) from error
    finally:
        await conn.close()


def _quote_identifier(name: str, what: str) -> str:
    parts = name.strip().split(".")
    if not all(_IDENTIFIER_RE.match(part) for part in parts):
        raise ValueError(f"VectorSearch: {what} {name!r} is not a valid identifier")
    return ".".join(f'"{part}"' for part in parts)


async def _embed(text: str, request: dict[str, Any], runtime_config: dict[str, Any]) -> list[float]:
    model = str(request.get("embeddingModel") or runtime_config.get("embeddingModel") or "").strip()
    if not model:
        raise ValueError("VectorSearch needs an embedding model: set embeddingModel on the Configs tab")
    base = str(
        runtime_config.get("embeddingBaseUrl") or runtime_config.get("litellmBaseUrl") or settings.litellm_base_url
    ).rstrip("/").removesuffix("/v1")
    key = str(
        runtime_config.get("embeddingApiKey")
        or runtime_config.get("litellmApiKey")
        or settings.litellm_api_key
        or settings.litellm_master_key
        or ""
    )
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(f"{base}/v1/embeddings", headers=headers, json={"model": model, "input": text})
    if response.status_code >= 500:
        raise RuntimeError(f"Embedding service returned HTTP {response.status_code}")
    if response.status_code != 200:
        raise ValueError(f"Embedding service returned HTTP {response.status_code}: {response.text[:200]}")
    try:
        return [float(item) for item in response.json()["data"][0]["embedding"]]
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise ValueError(f"Embedding service returned an unexpected response: {response.text[:200]}") from error


async def run_vector_search(request: dict[str, Any], runtime_config: dict[str, Any]) -> dict[str, Any]:
    table = _quote_identifier(str(request.get("table") or ""), "table")
    metric = str(request.get("metric") or "cosine").lower()
    if metric not in _VECTOR_OPERATORS:
        raise ValueError("VectorSearch: metric must be cosine, euclidean or dot")
    embedding_column = _quote_identifier(str(request.get("embeddingColumn") or "embedding"), "embeddingColumn")
    metadata_column = _quote_identifier(str(request.get("metadataColumn") or "metadata"), "metadataColumn")
    columns = [
        _quote_identifier(part, "returnColumns entry")
        for part in str(request.get("returnColumns") or "id, content, metadata").split(",")
        if part.strip()
    ]
    if not columns:
        raise ValueError("VectorSearch: returnColumns names no columns")
    top_k = max(1, int(request.get("topK") or 5))
    min_score = float(request.get("minScore") or 0)

    query = str(request.get("query") or "").strip()
    if not query:
        raise ValueError("VectorSearch requires a query")
    vector = "[" + ",".join(str(item) for item in await _embed(query, request, runtime_config)) + "]"

    parameters: list[Any] = [vector]
    where = ""
    metadata_filter = request.get("filter") or {}
    if metadata_filter:
        parameters.append(json.dumps(metadata_filter, ensure_ascii=False))
        where = f"WHERE {metadata_column} @> $2::text::jsonb"
    keep = ""
    if min_score:  # 0 means no filter: a dot product can rightly be negative
        parameters.append(min_score)
        keep = f"WHERE score >= ${len(parameters)}::float8 "
    score = _VECTOR_SCORES[metric].format(column=embedding_column)
    operator = _VECTOR_OPERATORS[metric]
    sql = (
        f"SELECT * FROM (SELECT {', '.join(columns)}, {score} AS score FROM {table} {where} "
        f"ORDER BY {embedding_column} {operator} $1::text::vector LIMIT {top_k}) AS ranked "
        f"{keep}ORDER BY score DESC"
    )
    conn = await _connect(runtime_config, str(request.get("connection") or ""))
    try:
        raw = await _run_statement(
            conn,
            sql,
            parameters,
            max_rows=top_k,
            timeout_s=float(request.get("timeoutS") or 30),
            read_only=True,
        )
    except ValueError:
        raise
    except Exception as error:
        raise _translate_error(error) from error
    finally:
        await conn.close()
    results = [dict(zip(raw["columns"], row)) for row in raw["rows"]]
    return {"table": str(request.get("table")), "metric": metric, "count": len(results), "results": results}
