"""Cache SQLite + full-text search."""

import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "elearn.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS courses (
    id INTEGER PRIMARY KEY,
    shortname TEXT,
    fullname TEXT
);

CREATE TABLE IF NOT EXISTS modules (
    id INTEGER PRIMARY KEY,
    course_id INTEGER,
    section_no INTEGER,
    section_name TEXT,
    type TEXT,
    name TEXT,
    url TEXT
);

CREATE TABLE IF NOT EXISTS files (
    module_id INTEGER,
    course_id INTEGER,
    filename TEXT,
    path TEXT,
    size INTEGER,
    sha1 TEXT,
    text_path TEXT,
    PRIMARY KEY (module_id, filename)
);

CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5(
    course_id UNINDEXED,
    module_id UNINDEXED,
    filename,
    body
);
"""


def connect(path=DB_PATH):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA)
    _migrate(connection)
    return connection


def _migrate(connection):
    """Tambah kolom yang belum ada di db lama."""
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(files)")}
    if "sha1" not in columns:
        connection.execute("ALTER TABLE files ADD COLUMN sha1 TEXT")
        connection.commit()


def save_courses(connection, courses):
    connection.executemany(
        "INSERT OR REPLACE INTO courses (id, shortname, fullname) VALUES (?, ?, ?)",
        [(c["id"], c.get("shortname", ""), c.get("name", "")) for c in courses],
    )
    connection.commit()


def save_modules(connection, course_id, sections):
    rows = []
    for section in sections:
        for module in section["modules"]:
            rows.append(
                (
                    module["id"],
                    course_id,
                    section["number"],
                    section["name"],
                    module["type"],
                    module["name"],
                    module["url"],
                )
            )
    connection.executemany(
        "INSERT OR REPLACE INTO modules "
        "(id, course_id, section_no, section_name, type, name, url) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    for table in ("files", "docs"):
        connection.executemany(
            f"UPDATE {table} SET course_id = ? WHERE module_id = ?",
            [(course_id, row[0]) for row in rows],
        )
    connection.commit()


def record_file(connection, module_id, course_id, filename, path, size, sha1=None, text_path=None):
    connection.execute(
        "INSERT OR REPLACE INTO files "
        "(module_id, course_id, filename, path, size, sha1, text_path) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            module_id,
            course_id,
            filename,
            str(path),
            size,
            sha1,
            str(text_path) if text_path else None,
        ),
    )
    connection.commit()


def already_indexed(connection, sha1):
    """True kalau isi file dengan sha1 ini udah pernah diekstrak."""
    return (
        connection.execute(
            "SELECT 1 FROM files JOIN docs ON files.module_id = docs.module_id "
            "AND files.filename = docs.filename "
            "WHERE files.sha1 = ? AND files.text_path IS NOT NULL LIMIT 1", (sha1,)
        ).fetchone()
        is not None
    )


def index_doc(connection, course_id, module_id, filename, body):
    connection.execute(
        "DELETE FROM docs WHERE module_id = ? AND filename = ?", (module_id, filename)
    )
    connection.execute(
        "INSERT INTO docs (course_id, module_id, filename, body) VALUES (?, ?, ?, ?)",
        (course_id, module_id, filename, body),
    )
    connection.commit()


def search(connection, query, limit=20):
    """Cari di semua teks materi. Balikin list dict."""
    if limit <= 0:
        raise ValueError("limit harus positif")
    if not query.strip():
        return []
    sql = (
        "SELECT course_id, module_id, filename, "
        "snippet(docs, 3, '[', ']', '...', 24) AS snippet "
        "FROM docs WHERE docs MATCH ? ORDER BY rank LIMIT ?"
    )
    try:
        rows = connection.execute(sql, (query, limit)).fetchall()
    except sqlite3.OperationalError:
        # Query mengandung sintaks FTS5 yang nggak valid (misal "AND" di akhir).
        # Coba lagi sebagai frasa biasa.
        phrase = '"' + query.replace('"', '""') + '"'
        rows = connection.execute(sql, (phrase, limit)).fetchall()
    return [dict(row) for row in rows]


def stats(connection):
    return {
        "courses": connection.execute("SELECT COUNT(*) FROM courses").fetchone()[0],
        "modules": connection.execute("SELECT COUNT(*) FROM modules").fetchone()[0],
        "files": connection.execute("SELECT COUNT(*) FROM files").fetchone()[0],
        "docs": connection.execute("SELECT COUNT(*) FROM docs").fetchone()[0],
    }
