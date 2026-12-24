import contextlib
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch
from pathlib import Path

from api_forge.connectors import SQLiteConnector, default_registry
from api_forge.starter import create_starter_database
from api_forge.errors import BadRequest
from api_forge.openapi import generate_openapi
from api_forge.cli import build_parser
from api_forge.server import make_server


class ApiForgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = create_starter_database(Path(self.tmp.name) / "starter.db")
        self.connector = SQLiteConnector(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_registry_creates_sqlite_connector(self):
        connector = default_registry().create("sqlite", str(self.db))
        self.assertIsInstance(connector, SQLiteConnector)

    def test_scan_finds_tables_columns_pks_and_fks(self):
        schema = self.connector.scan()
        self.assertEqual([table.name for table in schema.tables], ["authors", "books"])
        books = schema.table("books")
        self.assertIsNotNone(books)
        self.assertEqual([column.name for column in books.primary_key_columns], ["id"])
        self.assertEqual(books.foreign_keys[0].column, "author_id")
        self.assertEqual(books.foreign_keys[0].referenced_table, "authors")

    def test_openapi_generation(self):
        document = generate_openapi(self.connector.scan())
        self.assertEqual(document["openapi"], "3.1.0")
        self.assertIn("/api/authors", document["paths"])
        self.assertIn("/api/books/{id}", document["paths"])
        self.assertIn("post", document["paths"]["/api/books"])
        self.assertEqual(
            document["components"]["schemas"]["Books"]["properties"]["author_id"]["type"],
            "integer",
        )

    def test_service_validation_rejects_unknown_and_wrong_type(self):
        with self.assertRaises(BadRequest):
            self.connector.create_row("authors", {"name": "X", "nope": 1})
        with self.assertRaises(BadRequest):
            self.connector.create_row("books", {"author_id": "1", "title": "Bad"})

    def test_real_http_crud(self):
        server = make_server(SQLiteConnector(self.db), "127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            status, health = self._request(base + "/health")
            self.assertEqual(status, 200)
            self.assertEqual(health["status"], "ok")

            status, spec = self._request(base + "/openapi.json")
            self.assertEqual(status, 200)
            self.assertEqual(spec["openapi"], "3.1.0")

            status, authors = self._request(base + "/api/authors")
            self.assertEqual(status, 200)
            self.assertEqual(len(authors), 2)

            status, created = self._request(
                base + "/api/authors",
                method="POST",
                payload={"name": "Katherine Johnson", "country": "United States"},
            )
            self.assertEqual(status, 201)
            author_id = created["id"]

            status, patched = self._request(
                f"{base}/api/authors/{author_id}",
                method="PATCH",
                payload={"country": "USA"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(patched["country"], "USA")

            status, replaced = self._request(
                f"{base}/api/authors/{author_id}",
                method="PUT",
                payload={"name": "Katherine G. Johnson", "country": None},
            )
            self.assertEqual(status, 200)
            self.assertIsNone(replaced["country"])

            status, fetched = self._request(f"{base}/api/authors/{author_id}")
            self.assertEqual(status, 200)
            self.assertEqual(fetched["name"], "Katherine G. Johnson")

            status, _ = self._request(f"{base}/api/authors/{author_id}", method="DELETE")
            self.assertEqual(status, 204)

            with self.assertRaises(urllib.error.HTTPError) as raised:
                self._request(f"{base}/api/authors/{author_id}")
            self.assertEqual(raised.exception.code, 404)
            error = json.loads(raised.exception.read().decode("utf-8"))
            self.assertEqual(error["error"]["code"], "not_found")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_schema_refresh_without_restart(self):
        server = make_server(
            SQLiteConnector(self.db),
            "127.0.0.1",
            0,
            schema_refresh_interval=0,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            _, before = self._request(base + "/openapi.json")
            self.assertNotIn("/api/tags", before["paths"])
            self.assertNotIn(
                "pen_name",
                before["components"]["schemas"]["Authors"]["properties"],
            )

            with sqlite3.connect(self.db) as connection:
                connection.execute(
                    "CREATE TABLE tags (id INTEGER PRIMARY KEY, label TEXT NOT NULL)"
                )
                connection.execute(
                    "INSERT INTO tags (label) VALUES (?)", ("science",)
                )
                connection.execute("ALTER TABLE authors ADD COLUMN pen_name TEXT")
                connection.execute(
                    "UPDATE authors SET pen_name = ? WHERE id = 1", ("Ada",)
                )

            _, after = self._request(base + "/openapi.json")
            self.assertIn("/api/tags", after["paths"])
            self.assertIn(
                "pen_name",
                after["components"]["schemas"]["Authors"]["properties"],
            )

            status, tags = self._request(base + "/api/tags")
            self.assertEqual(status, 200)
            self.assertEqual(tags, [{"id": 1, "label": "science"}])

            status, author = self._request(base + "/api/authors/1")
            self.assertEqual(status, 200)
            self.assertEqual(author["pen_name"], "Ada")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_cli_init_is_primary_starter_command(self):
        parser = build_parser()
        self.assertEqual(parser.parse_args(["init"]).command, "init")
        self.assertEqual(parser.parse_args(["init"]).db, "starter.db")
        self.assertNotIn("demo", parser.format_help())

    def test_cli_cloud_environment_defaults(self):
        env = {
            "API_FORGE_CONNECTOR": "sqlite",
            "API_FORGE_DB": "/data/app.db",
            "API_FORGE_HOST": "0.0.0.0",
            "PORT": "9000",
            "API_FORGE_SCHEMA_REFRESH_SECONDS": "0",
        }
        with patch.dict(os.environ, env, clear=True):
            args = build_parser().parse_args(["serve"])
        self.assertEqual(args.db, "/data/app.db")
        self.assertEqual(args.host, "0.0.0.0")
        self.assertEqual(args.port, 9000)
        self.assertEqual(args.schema_refresh_seconds, 0)

    def test_cli_serve_flags_override_invalid_environment_defaults(self):
        for port_var in ("API_FORGE_PORT", "PORT"):
            with self.subTest(port_var=port_var), patch.dict(
                os.environ,
                {port_var: "not-a-port", "API_FORGE_SCHEMA_REFRESH_SECONDS": "not-a-number"},
                clear=True,
            ):
                args = build_parser().parse_args([
                    "serve", "--db", "starter.db", "--port", "9000",
                    "--schema-refresh-seconds", "0",
                ])
                self.assertEqual(args.port, 9000)
                self.assertEqual(args.schema_refresh_seconds, 0.0)

    def test_cli_unrelated_commands_ignore_invalid_serve_defaults(self):
        with patch.dict(os.environ, {
            "API_FORGE_PORT": "bad", "API_FORGE_SCHEMA_REFRESH_SECONDS": "bad",
        }, clear=True):
            for argv in (["init"], ["scan", "--db", "starter.db"],
                         ["openapi", "--db", "starter.db"], ["credits", "balance"]):
                with self.subTest(argv=argv):
                    self.assertEqual(build_parser().parse_args(argv).command, argv[0])
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    build_parser().parse_args(["--help"])
            self.assertEqual(raised.exception.code, 0)

    def test_cli_invalid_serve_default_still_errors_when_used(self):
        for env in ({"PORT": "bad"}, {"API_FORGE_PORT": "bad"},
                    {"API_FORGE_SCHEMA_REFRESH_SECONDS": "bad"}):
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as raised:
                        build_parser().parse_args(["serve", "--db", "starter.db"])
                self.assertEqual(raised.exception.code, 2)

    def test_cli_api_forge_port_takes_precedence_over_port(self):
        with patch.dict(os.environ, {"API_FORGE_PORT": "8123", "PORT": "bad"}, clear=True):
            args = build_parser().parse_args(["serve", "--db", "starter.db"])
            self.assertEqual(args.port, 8123)

    @staticmethod
    def _request(url, *, method="GET", payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            body = response.read()
            return response.status, json.loads(body.decode("utf-8")) if body else None


if __name__ == "__main__":
    unittest.main()
