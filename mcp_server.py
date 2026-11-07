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
from contextlib import closing
from pathlib import Path

from mcp.server.mcpserver import MCPServer

import db
from activity import get_assignments as _get_assignments
from activity import get_assignment_overview
from activity import get_deadlines as _get_deadlines
from client import get_client
from courses import get_contents, list_courses as _list_courses
from download import download_course, download_module, safe_name
from extract import extract_markdown

MAX_CHARS = max(1, int(os.getenv("ELEARN_MAX_CHARS", "20000")))

server = MCPServer(
    "elearn",
    instructions=(
        "Akses elearning.umn.ac.id (Moodle UMN). Alur yang disarankan: "
        "list_courses() buat tau id matkul, list_materials(course_id) buat lihat "
        "section dan modulnya, lalu fetch_material(module_id) buat baca isinya "
        "sebagai Markdown. search_materials(query) nyari di materi yang udah "
        "pernah di-fetch. get_deadlines() buat deadline, get_assignments(course_id) "
        "buat status submit tugas. get_assignments() tanpa course_id memberi rekap "
        "minggu ini zona Jakarta dan tugas belum dikumpulkan/overdue dari Moodle terbaru. "
        "sync_course(course_id) mengunduh semua materi; periksa complete dan errors. "
        "Kalau truncated=true, pakai read_material dengan "
        "module_id, filename, dan next_offset untuk baca lanjutannya."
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
    courses = _list_courses(client())
    with closing(db.connect()) as connection:
        db.save_courses(connection, courses)
    return courses


@server.tool(structured_output=False)
@safe_tool
def list_materials(course_id: int) -> list[dict]:
    """Isi satu matkul: section beserta modul di dalamnya.

    Modul bertipe `resource` atau `folder` isinya file beneran dan bisa
    di-fetch. Tipe lain (assign, forum, url, quiz, zoom) bukan file.
    """
    sections = get_contents(client(), course_id)
    with closing(db.connect()) as connection:
        db.save_modules(connection, course_id, sections)
    return [
        {
            "section": section["name"],
            "modules": [
                {"id": module["id"], "type": module["type"], "name": module["name"]}
                for module in section["modules"]
            ],
        }
        for section in sections
    ]


def _index_file(connection, module_id, course_id, path, size):
    # Jangan biarkan hasil pencarian lama mewakili file baru yang gagal diekstrak.
    connection.execute(
        "DELETE FROM docs WHERE module_id = ? AND filename = ?", (module_id, path.name)
    )
    db.record_file(connection, module_id, course_id, path.name, path, size)
    result = {"module_id": module_id, "filename": path.name, "path": str(path),
              "size": size, "markdown": "", "truncated": False, "next_offset": None}
    try:
        markdown = extract_markdown(path)
    except Exception as error:
        return dict(result, status="error", error=f"{type(error).__name__}: {error}")
    if markdown is None:
        return dict(result, status="unsupported")
    if not markdown.strip():
        return dict(result, status="empty")

    digest = hashlib.sha1(path.read_bytes()).hexdigest()
    duplicate = db.already_indexed(connection, digest)
    text_path = path.with_suffix(path.suffix + ".md")
    text_path.write_text(markdown, encoding="utf-8")
    if not duplicate:
        db.index_doc(connection, course_id, module_id, path.name, markdown)
    db.record_file(connection, module_id, course_id, path.name, path, size, digest, text_path)
    truncated = len(markdown) > MAX_CHARS
    return dict(result, status="indexed", markdown=markdown[:MAX_CHARS],
                truncated=truncated, next_offset=MAX_CHARS if truncated else None)


@server.tool(structured_output=False)
@safe_tool
def fetch_material(module_id: int, modtype: str = "resource") -> dict:
    """Download, index, dan baca materi. Jika truncated, lanjutkan lewat read_material."""
    with closing(db.connect()) as connection:
        row = connection.execute(
            "SELECT modules.course_id, modules.section_name, courses.shortname "
            "FROM modules LEFT JOIN courses ON modules.course_id = courses.id "
            "WHERE modules.id = ?", (module_id,)
        ).fetchone()
        course_id = row["course_id"] if row else 0
        subdir = ""
        if row:
            shortname = row["shortname"]
            if not shortname:
                courses = _list_courses(client(), strict=True)
                db.save_courses(connection, courses)
                course = next((course for course in courses if course["id"] == course_id), None)
                if course is None:
                    raise ValueError("Matkul tidak ditemukan; jalankan list_courses dan list_materials lagi.")
                shortname = course["shortname"]
            subject = safe_name(shortname or f"course-{course_id}")
            subdir = f"{subject}/{safe_name(row['section_name'])}"
        errors = []
        try:
            saved = download_module(client(), module_id, modtype, subdir)
        except Exception as error:
            saved = getattr(error, "saved", [])
            if not saved:
                raise
            errors.append(f"{type(error).__name__}: {error}")
        files = [
            _index_file(connection, module_id, course_id, path, size)
            for path, size in saved
        ]
    return {"files": files, "errors": errors,
            "complete": not errors and all(item["status"] == "indexed" for item in files)}


@server.tool(structured_output=False)
@safe_tool
def read_material(module_id: int, filename: str, offset: int = 0, limit: int = MAX_CHARS) -> dict:
    """Baca potongan Markdown tersimpan tanpa download; offset dihitung dalam karakter."""
    if offset < 0 or not 1 <= limit <= MAX_CHARS:
        raise ValueError(f"offset harus >= 0 dan limit harus 1..{MAX_CHARS}")
    with closing(db.connect()) as connection:
        row = connection.execute(
            "SELECT text_path FROM files WHERE module_id = ? AND filename = ?",
            (module_id, filename),
        ).fetchone()
    if not row or not row["text_path"]:
        raise ValueError("Materi belum diekstrak. Jalankan fetch_material dulu.")
    markdown = Path(row["text_path"]).read_text(encoding="utf-8")
    end = min(offset + limit, len(markdown))
    return {"module_id": module_id, "filename": filename, "offset": offset,
            "markdown": markdown[offset:end], "truncated": end < len(markdown),
            "next_offset": end if end < len(markdown) else None}


@server.tool(structured_output=False)
@safe_tool
def search_materials(query: str, limit: int = 10) -> list[dict]:
    """Cari di teks materi yang udah pernah di-fetch atau di-sync.

    Balikin nama file dan potongan teks di sekitar kata yang cocok.
    """
    with closing(db.connect()) as connection:
        return db.search(connection, query, limit)


@server.tool(structured_output=False)
@safe_tool
def get_deadlines(days: int = 30) -> list[dict]:
    """Deadline dan event kalender dalam `days` hari ke depan."""
    return _get_deadlines(client(), days)


@server.tool(structured_output=False)
@safe_tool
def get_assignments(course_id: int | None = None, this_week: bool = False) -> list[dict] | dict:
    """Tanpa course_id: rekap minggu Jakarta + unsubmitted/overdue, diperiksa langsung.

    course_id saja mempertahankan daftar tugas satu matkul. this_week=True
    membatasi rekap mingguan ke matkul tersebut. Periksa complete, unknown, errors.
    """
    if course_id is None or this_week:
        return get_assignment_overview(client(), course_id)
    return _get_assignments(client(), course_id)


@server.tool(structured_output=False)
@safe_tool
def sync_course(course_id: int, limit: int | None = None, force: bool = False) -> dict:
    """Periksa semua materi terbaru, simpan perubahan/versi lama, lalu index.

    limit opsional membatasi modul yang diperiksa, termasuk file lokal.
    complete=False berarti ada kegagalan atau batas limit belum mencakup semua.
    """
    if course_id <= 0:
        raise ValueError("course_id harus positif")
    if limit is not None and limit <= 0:
        raise ValueError("limit harus positif")
    with closing(db.connect()) as connection:
        courses = {course["id"]: course for course in _list_courses(client(), strict=True)}
        db.save_courses(connection, courses.values())
        course = courses.get(course_id)
        shortname = course["shortname"] if course else f"course-{course_id}"
        sections = get_contents(client(), course_id)
        db.save_modules(connection, course_id, sections)
        results = download_course(
            client(), course_id, shortname, limit=limit, connection=connection,
            sections=sections, force=force,
        )
        downloaded = unchanged = skipped = failed = indexed = 0
        errors = []
        for item in results:
            module_id = item["module"]["id"]
            if item["error"]:
                failed += 1
                errors.append({"module_id": module_id, "error": str(item["error"])})
            saved = item["saved"]
            changed = item.get("changed", [] if item["skipped"] else saved)
            downloaded += len(changed)
            unchanged += len(saved) - len(changed)
            if item["skipped"]:
                skipped += 1
                if not saved:
                    rows = connection.execute(
                        "SELECT path, size FROM files WHERE module_id = ?", (module_id,)
                    ).fetchall()
                    saved = [(Path(row["path"]), row["size"]) for row in rows]
            changed_paths = {path for path, _ in changed}
            for path, size in saved:
                row = connection.execute(
                    "SELECT path, text_path FROM files WHERE module_id = ? AND filename = ?",
                    (module_id, path.name),
                ).fetchone()
                if (not force and path not in changed_paths and row
                        and row["path"] == str(path) and row["text_path"]
                        and Path(row["text_path"]).exists()):
                    continue
                result = _index_file(connection, module_id, course_id, path, size)
                if result["status"] == "indexed":
                    indexed += 1
                else:
                    errors.append({"module_id": module_id, "filename": path.name,
                                   "status": result["status"], "error": result.get("error")})
        total = sum(module["type"] in {"resource", "folder"}
                    for section in sections for module in section["modules"])
        limited = len(results) < total
        return {"downloaded": downloaded, "unchanged": unchanged, "skipped": skipped,
                "failed": failed, "indexed": indexed, "errors": errors,
                "checked": len(results), "total": total, "limited": limited,
                "complete": not limited and not errors}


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
