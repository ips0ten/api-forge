"""Real SQLite connector.

Identifiers are never taken directly from API input: table and column names
must exist in the freshly scanned schema before they are quoted into SQL.
Values are always bound parameters.
"""

from __future__ import annotations

import base64
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from ..errors import BadRequest, Conflict, MethodNotAllowed, NotFound
from ..models import Column, DatabaseSchema, ForeignKey, Table
from .base import Connector


def _json_row(row: sqlite3.Row, table: Table) -> dict[str, Any]:
    values = dict(row)
    for column in table.columns:
        value = values.get(column.name)
        if isinstance(value, bytes):
            values[column.name] = base64.b64encode(value).decode("ascii")
        elif value is not None and "BOOL" in column.declared_type.upper():
            values[column.name] = bool(value)
    return values


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


class SQLiteConnector(Connector):
    name = "sqlite"

    def __init__(self, database: str | Path):
        self.database = str(database)
        self._schema: DatabaseSchema | None = None

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # Connection's context manager handles transactions, not handle lifetime.
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection

    def scan(self) -> DatabaseSchema:
        with self._connect() as connection:
            table_rows = connection.execute(
                """
                SELECT name, sql FROM sqlite_master
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                ORDER BY name
                """
            ).fetchall()
            tables: list[Table] = []
            for table_row in table_rows:
                table_name = table_row["name"]
                create_sql = (table_row["sql"] or "").upper()
                columns = []
                for row in connection.execute(f"PRAGMA table_info({_quote(table_name)})"):
                    columns.append(
                        Column(
                            name=row["name"],
                            declared_type=row["type"] or "TEXT",
                            nullable=not bool(row["notnull"]) and not bool(row["pk"]),
                            primary_key=bool(row["pk"]),
                            default=None if row["dflt_value"] is None else str(row["dflt_value"]),
                            autoincrement=bool(row["pk"]) and "AUTOINCREMENT" in create_sql,
                        )
                    )
                foreign_keys = tuple(
                    ForeignKey(
                        column=row["from"],
                        referenced_table=row["table"],
                        referenced_column=row["to"],
                        on_update=row["on_update"],
                        on_delete=row["on_delete"],
                    )
                    for row in connection.execute(f"PRAGMA foreign_key_list({_quote(table_name)})")
                )
                tables.append(Table(table_name, tuple(columns), foreign_keys))
        self._schema = DatabaseSchema(self.name, tuple(tables))
        return self._schema

    def _table(self, name: str) -> Table:
        schema = self._schema or self.scan()
        table = schema.table(name)
        if table is None:
            raise NotFound(f"unknown table: {name}")
        return table

    def _primary_key(self, table: Table) -> Column:
        keys = table.primary_key_columns
        if len(keys) != 1:
            raise MethodNotAllowed(
                f"table {table.name} does not have a single-column primary key"
            )
        return keys[0]

    def _validate_values(
        self, table: Table, values: dict[str, Any], *, partial: bool, creating: bool
    ) -> dict[str, Any]:
        if not isinstance(values, dict):
            raise BadRequest("request body must be a JSON object")
        unknown = sorted(set(values) - set(table.column_names))
        if unknown:
            raise BadRequest(f"unknown column(s) for {table.name}: {', '.join(unknown)}")
        if partial and not values:
            raise BadRequest("request body must contain at least one column")

        validated: dict[str, Any] = {}
        for column in table.columns:
            if column.name not in values:
                required = (
                    not partial
                    and (not column.nullable or not creating)
                    and column.default is None
                    and not column.autoincrement
                    and not (creating and column.primary_key and _is_integer(column))
                    and not (not creating and column.primary_key)
                )
                if required:
                    raise BadRequest(f"missing required column: {column.name}")
                continue
            value = values[column.name]
            if value is None:
                if not column.nullable:
                    raise BadRequest(f"column {column.name} must not be null")
            else:
                _validate_type(column, value)
            if value is not None and "BLOB" in column.declared_type.upper():
                value = base64.b64decode(value, validate=True)
            validated[column.name] = value
        return validated

    def list_rows(self, table: str, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        schema_table = self._table(table)
        if not 1 <= limit <= 1000:
            raise BadRequest("limit must be between 1 and 1000")
        if offset < 0:
            raise BadRequest("offset must not be negative")
        columns = ", ".join(_quote(name) for name in schema_table.column_names)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT {columns} FROM {_quote(schema_table.name)} LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [_json_row(row, schema_table) for row in rows]

    def get_row(self, table: str, key: Any) -> dict[str, Any] | None:
        schema_table = self._table(table)
        pk = self._primary_key(schema_table)
        columns = ", ".join(_quote(name) for name in schema_table.column_names)
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT {columns} FROM {_quote(schema_table.name)} "
                f"WHERE {_quote(pk.name)} = ?",
                (_coerce_key(pk, key),),
            ).fetchone()
        return _json_row(row, schema_table) if row is not None else None

    def create_row(self, table: str, values: dict[str, Any]) -> dict[str, Any]:
        schema_table = self._table(table)
        validated = self._validate_values(schema_table, values, partial=False, creating=True)
        names = list(validated)
        try:
            with self._connect() as connection:
                if names:
                    placeholders = ", ".join("?" for _ in names)
                    cursor = connection.execute(
                        f"INSERT INTO {_quote(schema_table.name)} "
                        f"({', '.join(_quote(name) for name in names)}) VALUES ({placeholders})",
                        [validated[name] for name in names],
                    )
                else:
                    cursor = connection.execute(
                        f"INSERT INTO {_quote(schema_table.name)} DEFAULT VALUES"
                    )
                row_id = cursor.lastrowid
        except sqlite3.IntegrityError as exc:
            raise Conflict(str(exc)) from exc

        keys = schema_table.primary_key_columns
        if len(keys) == 1:
            key_value = validated.get(keys[0].name, row_id)
            created = self.get_row(table, key_value)
            if created is not None:
                return created
        return validated

    def update_row(
        self, table: str, key: Any, values: dict[str, Any], *, partial: bool
    ) -> dict[str, Any] | None:
        schema_table = self._table(table)
        pk = self._primary_key(schema_table)
        validated = self._validate_values(schema_table, values, partial=partial, creating=False)
        if pk.name in validated and str(validated[pk.name]) != str(_coerce_key(pk, key)):
            raise BadRequest("primary key cannot be changed")
        assignments = [name for name in validated if name != pk.name]
        if not assignments:
            raise BadRequest("request body must contain at least one updatable column")
        sql = (
            f"UPDATE {_quote(schema_table.name)} SET "
            + ", ".join(f"{_quote(name)} = ?" for name in assignments)
            + f" WHERE {_quote(pk.name)} = ?"
        )
        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    sql, [validated[name] for name in assignments] + [_coerce_key(pk, key)]
                )
                if cursor.rowcount == 0:
                    return None
        except sqlite3.IntegrityError as exc:
            raise Conflict(str(exc)) from exc
        return self.get_row(table, key)

    def delete_row(self, table: str, key: Any) -> bool:
        schema_table = self._table(table)
        pk = self._primary_key(schema_table)
        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    f"DELETE FROM {_quote(schema_table.name)} WHERE {_quote(pk.name)} = ?",
                    (_coerce_key(pk, key),),
                )
                return cursor.rowcount > 0
        except sqlite3.IntegrityError as exc:
            raise Conflict(str(exc)) from exc


def _is_integer(column: Column) -> bool:
    return "INT" in column.declared_type.upper()


def _coerce_key(column: Column, key: Any) -> Any:
    if _is_integer(column):
        try:
            return int(key)
        except (TypeError, ValueError) as exc:
            raise BadRequest(f"primary key {column.name} must be an integer") from exc
    return str(key)


def _validate_type(column: Column, value: Any) -> None:
    declared = column.declared_type.upper()
    if "BOOL" in declared:
        valid = isinstance(value, bool)
        expected = "boolean"
    elif "INT" in declared:
        valid = isinstance(value, int) and not isinstance(value, bool)
        expected = "integer"
    elif any(token in declared for token in ("REAL", "FLOA", "DOUB", "NUMERIC", "DECIMAL")):
        valid = isinstance(value, (int, float)) and not isinstance(value, bool)
        expected = "number"
    elif "BLOB" in declared:
        valid = isinstance(value, str)
        if valid:
            try:
                base64.b64decode(value, validate=True)
            except ValueError:
                valid = False
        expected = "base64 string"
    else:
        valid = isinstance(value, str)
        expected = "string"
    if not valid:
        raise BadRequest(f"column {column.name} must be {expected}")
