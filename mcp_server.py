"""MCP server buat Elearn.

Jalanin sebagai server stdio:

    python mcp_server.py

Atau cek daftar tool tanpa jalanin server:

    python mcp_server.py --check

Contoh config Claude Desktop / Vibe:

    {
      "mcpServers": {
        "elearn": {
          "command": "python",
          "args": ["C:/Users/chris/Documents/Project_Random/Elearn/mcp_server.py"]
        }
      }
    }
"""

import functools
import hashlib
import os
import sys

from mcp.server.mcpserver import MCPServer

import db
from activity import get_assignments as _get_assignments
from activity import get_deadlines as _get_deadlines
from client import get_client
from courses import get_contents, list_courses as _list_courses
from download import download_course, download_module
from extract import extract_markdown

MAX_CHARS = int(os.getenv("ELEARN_MAX_CHARS", "20000"))

server = MCPServer(
    "elearn",
    instructions=(
        "Akses elearning.umn.ac.id (Moodle UMN). Alur yang disarankan: "
        "list_courses() buat tau id matkul, list_materials(course_id) buat lihat "
        "section dan modulnya, lalu fetch_material(module_id) buat baca isinya "
        "sebagai Markdown. search_materials(query) nyari di materi yang udah "
        "pernah di-fetch. get_deadlines() buat deadline, get_assignments(course_id) "
        "buat status submit tugas."
    ),
)

_client = None


def client():
    """Satu client dipakai bareng semua tool, biar sesi dan rate limit-nya nyambung."""
    global _client
    if _client is None:
        _client = get_client()
    return _client


def safe_tool(function):
    """Exception di dalam tool balik sebagai {"error": ...}.

    Tanpa ini, exception yang lolos bikin server nggak ngirim respons sama
    sekali dan client nunggu selamanya — bukan error yang kebaca, tapi hang.
    """

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except Exception as error:
            return {"error": f"{type(error).__name__}: {error}"}

    return wrapper


@server.tool(structured_output=False)
@safe_tool
def list_courses() -> list[dict]:
    """Daftar matkul yang diikuti: id, shortname, dan nama lengkap."""
    return _list_courses(client())


@server.tool(structured_output=False)
@safe_tool
def list_materials(course_id: int) -> list[dict]:
    """Isi satu matkul: section beserta modul di dalamnya.

    Modul bertipe `resource` atau `folder` isinya file beneran dan bisa
    di-fetch. Tipe lain (assign, forum, url, quiz, zoom) bukan file.
    """
    return [
        {
            "section": section["name"],
            "modules": [
                {"id": module["id"], "type": module["type"], "name": module["name"]}
                for module in section["modules"]
            ],
        }
        for section in get_contents(client(), course_id)
    ]


@server.tool(structured_output=False)
@safe_tool
def fetch_material(module_id: int, modtype: str = "resource") -> dict:
    """Download satu materi, ekstrak jadi Markdown, dan index biar bisa dicari.

    Balikin isi Markdown (dipotong MAX_CHARS) plus path file di disk.
    """
    connection = db.connect()
    row = connection.execute(
        "SELECT course_id FROM modules WHERE id = ?", (module_id,)
    ).fetchone()
    course_id = row["course_id"] if row else 0

    files = []
    for path, size in download_module(client(), module_id, modtype):
        try:
            markdown = extract_markdown(path)
        except Exception:
            markdown = None

        if markdown:
            # Course sering punya file identik di beberapa modul. Cek hash dulu
            # biar search nggak balikin hasil dobel.
            digest = hashlib.sha1(path.read_bytes()).hexdigest()
            duplicate = db.already_indexed(connection, digest)
            text_path = path.with_suffix(path.suffix + ".md")
            text_path.write_text(markdown, encoding="utf-8")
            db.record_file(
                connection, module_id, course_id, path.name, path, size, digest, text_path
            )
            if not duplicate:
                db.index_doc(connection, course_id, module_id, path.name, markdown)

        files.append(
            {
                "path": str(path),
                "size": size,
                "markdown": (markdown or "")[:MAX_CHARS],
                "truncated": bool(markdown and len(markdown) > MAX_CHARS),
            }
        )
    return {"files": files}


@server.tool(structured_output=False)
@safe_tool
def search_materials(query: str, limit: int = 10) -> list[dict]:
    """Cari di teks materi yang udah pernah di-fetch atau di-sync.

    Balikin nama file dan potongan teks di sekitar kata yang cocok.
    """
    return db.search(db.connect(), query, limit)


@server.tool(structured_output=False)
@safe_tool
def get_deadlines(days: int = 30) -> list[dict]:
    """Deadline dan event kalender dalam `days` hari ke depan."""
    return _get_deadlines(client(), days)


@server.tool(structured_output=False)
@safe_tool
def get_assignments(course_id: int) -> list[dict]:
    """Daftar tugas satu matkul: nama, due date, dan status submit."""
    return _get_assignments(client(), course_id)


@server.tool(structured_output=False)
@safe_tool
def sync_course(course_id: int, limit: int = 20) -> dict:
    """Download materi satu matkul (maksimal `limit` modul) lalu index.

    Pakai ini kalau mau nyiapin banyak materi sekaligus sebelum search.
    """
    connection = db.connect()
    courses = {course["id"]: course for course in _list_courses(client())}
    course = courses.get(course_id)
    shortname = course["shortname"] if course else f"course-{course_id}"

    results = download_course(
        client(), course_id, shortname, limit=limit, connection=connection
    )

    downloaded = skipped = failed = 0
    for item in results:
        module = item["module"]
        if item["error"]:
            failed += 1
            continue
        if item["skipped"]:
            skipped += 1
            continue
        for path, size in item["saved"]:
            db.record_file(connection, module["id"], course_id, path.name, path, size)
            try:
                markdown = extract_markdown(path)
            except Exception:
                markdown = None
            if markdown:
                digest = hashlib.sha1(path.read_bytes()).hexdigest()
                duplicate = db.already_indexed(connection, digest)
                text_path = path.with_suffix(path.suffix + ".md")
                text_path.write_text(markdown, encoding="utf-8")
                db.record_file(
                    connection, module["id"], course_id, path.name, path, size, digest, text_path
                )
                if not duplicate:
                    db.index_doc(connection, course_id, module["id"], path.name, markdown)
            downloaded += 1

    return {"downloaded": downloaded, "skipped": skipped, "failed": failed}


def main():
    if "--check" in sys.argv:
        import asyncio

        for tool in asyncio.run(server.list_tools()):
            first_line = (tool.description or "").strip().splitlines()
            print(f"{tool.name}: {first_line[0] if first_line else ''}")
        return 0

    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
