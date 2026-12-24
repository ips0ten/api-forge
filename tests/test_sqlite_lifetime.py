"""Check that real SQLite handles close at operation boundaries."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from api_forge.connectors import SQLiteConnector
from api_forge.errors import Conflict
from api_forge.starter import create_starter_database


class SQLiteLifetimeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "starter.db"
        self.connections = []
        connect = sqlite3.connect

        def track(*args, **kwargs):
            connection = connect(*args, **kwargs)
            self.connections.append(connection)
            return connection

        # Keep real handles alive to distinguish explicit close from GC.
        patcher = patch("sqlite3.connect", side_effect=track)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.close_tracked)

    def close_tracked(self):
        for connection in self.connections:
            connection.close()

    def assert_closed(self, operation):
        start = len(self.connections)
        result = operation()
        opened = self.connections[start:]
        self.assertTrue(opened, "operation must open a real SQLite connection")
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")
        return result

    def test_scan_and_read_close_connections(self):
        create_starter_database(self.db)
        connector = SQLiteConnector(self.db)
        self.assert_closed(connector.scan)
        self.assertEqual(len(self.assert_closed(lambda: connector.list_rows("authors"))), 2)
        self.assertEqual(
            self.assert_closed(lambda: connector.get_row("authors", 1))["name"],
            "Ada Lovelace",
        )

    def test_starter_and_crud_close_connections_without_losing_commits(self):
        self.assert_closed(lambda: create_starter_database(self.db))
        connector = SQLiteConnector(self.db)
        self.assert_closed(connector.scan)
        rows = self.assert_closed(lambda: connector.list_rows("authors"))
        self.assertEqual(len(rows), 2)
        created = self.assert_closed(
            lambda: connector.create_row("authors", {"name": "Test Author"})
        )
        key = created["id"]
        self.assertEqual(
            self.assert_closed(lambda: connector.get_row("authors", key))["name"],
            "Test Author",
        )
        self.assertEqual(
            self.assert_closed(
                lambda: connector.update_row("authors", key, {"name": "Updated"}, partial=True)
            )["name"],
            "Updated",
        )
        self.assertTrue(self.assert_closed(lambda: connector.delete_row("authors", key)))
        self.assertIsNone(self.assert_closed(lambda: connector.get_row("authors", key)))
        self.assertIsNone(
            self.assert_closed(
                lambda: connector.update_row("authors", key, {"name": "Missing"}, partial=True)
            )
        )
        self.assertFalse(self.assert_closed(lambda: connector.delete_row("authors", key)))

    def test_conflict_closes_connection_and_next_write_succeeds(self):
        create_starter_database(self.db)
        connector = SQLiteConnector(self.db)
        connector.scan()

        def invalid_write():
            with self.assertRaises(Conflict):
                connector.create_row("books", {"author_id": 9999, "title": "Invalid"})
        self.assert_closed(invalid_write)
        created = self.assert_closed(
            lambda: connector.create_row("books", {"author_id": 1, "title": "Valid"})
        )
        self.assertEqual(created["title"], "Valid")
        self.assertEqual(len(connector.list_rows("books")), 3)

    def test_starter_sql_error_closes_connection(self):
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("CREATE VIEW books AS SELECT 1 AS id")

        def invalid_init():
            with self.assertRaises(sqlite3.OperationalError):
                create_starter_database(self.db)
        self.assert_closed(invalid_init)


if __name__ == "__main__":
    unittest.main()
