"""Create a small, reproducible starter database with sample data."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path


def create_starter_database(path: str | Path) -> Path:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(destination)) as connection, connection:
        connection.executescript(
            """
            DROP TABLE IF EXISTS books;
            DROP TABLE IF EXISTS authors;
            CREATE TABLE authors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                country TEXT
            );
            CREATE TABLE books (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                author_id INTEGER NOT NULL REFERENCES authors(id),
                title TEXT NOT NULL,
                year INTEGER,
                price REAL NOT NULL DEFAULT 0
            );
            INSERT INTO authors (name, country) VALUES
                ('Ada Lovelace', 'United Kingdom'),
                ('Grace Hopper', 'United States');
            INSERT INTO books (author_id, title, year, price) VALUES
                (1, 'Notes on the Analytical Engine', 1843, 19.9),
                (2, 'Compilers and Cobol', 1952, 24.5);
            """
        )
    return destination
