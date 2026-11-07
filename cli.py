"""CLI buat Elearn.

    python cli.py courses [--verify]
    python cli.py contents 1198
    python cli.py get 5861 --subdir IS589
    python cli.py sync 1198 [--limit N] [--force]
    python cli.py index
    python cli.py search "service management"
    python cli.py stats
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

import requests

import db
from activity import get_assignment_overview, get_assignments, get_deadlines, get_forums
from client import get_client
from courses import get_contents, list_courses
from download import download_course, download_module
from extract import extract_markdown
from login import LoginError

NEEDS_CLIENT = {"courses", "contents", "get", "sync", "deadlines", "assignments", "forums"}


def cmd_courses(client, args):
    for course in list_courses(client):
        short = course.get("shortname") or ""
        mark = ""
        if args.verify:
            try:
                client.get(f'/course/view.php?id={course["id"]}')
            except requests.HTTPError as error:
                mark = f"  [{error.response.status_code}]"
        print(f'{course["id"]:>5}  {short:<14} {course["name"]}{mark}')


def cmd_contents(client, args):
    sections = get_contents(client, args.course_id)
    total = 0
    for section in sections:
        print(f'[{section["number"]:>2}] {section["name"]}')
        for module in section["modules"]:
            total += 1
            print(f'      {module["id"]:>6}  {module["type"]:<10} {module["name"][:60]}')
    print(f"\n{len(sections)} section, {total} modul")


def cmd_get(client, args):
    results = download_module(client, args.module_id, args.type, args.subdir)
    for path, size in results:
        print(f"{path}  ({size:,} bytes)")


def cmd_deadlines(client, args):
    events = get_deadlines(client, args.days)
    if not events:
        print(f"nggak ada deadline dalam {args.days} hari")
        return
    for event in events:
        mark = "  [OVERDUE]" if event["overdue"] else ""
        print(f'{event["time"]:<34} {event["course"]:<15} {event["name"][:42]}{mark}')
        if event["action"]:
            print(f'{"":34} -> {event["action"]}')
    print(f"\n{len(events)} event dalam {args.days} hari")


def cmd_assignments(client, args):
    if args.course_id is None or args.this_week:
        print(json.dumps(get_assignment_overview(client, args.course_id),
                         ensure_ascii=False, indent=2))
        return
    assignments = get_assignments(client, args.course_id)
    if not assignments:
        print("nggak ada tugas")
        return

    # Course sering punya tugas yang sama diulang di banyak section.
    # Kelompokin biar yang tampil cuma kombinasi unik.
    grouped = {}
    for item in assignments:
        key = (item["name"], item["due"], item["status"])
        grouped.setdefault(key, 0)
        grouped[key] += 1

    for (name, due, status), count in grouped.items():
        suffix = f"  (x{count})" if count > 1 else ""
        print(f"{due:<34} {status:<24} {name[:38]}{suffix}")
    print(f"\n{len(assignments)} tugas, {len(grouped)} unik")


def cmd_forums(client, args):
    forums = get_forums(client, args.course_id)
    if not forums:
        print("nggak ada diskusi")
        return
    for entry in forums:
        print(f'[{entry["forum"]["name"]}]')
        for discussion in entry["discussions"]:
            print(f'  {discussion["replies"]:>3} balasan  {discussion["subject"][:45]}')
            print(f'             {discussion["author"][:55]}')
    total = sum(len(entry["discussions"]) for entry in forums)
    print(f"\n{len(forums)} forum, {total} diskusi")


def cmd_sync(client, args):
    connection = db.connect()
    courses = {course["id"]: course for course in list_courses(client, strict=True)}
    db.save_courses(connection, courses.values())

    course = courses.get(args.course_id)
    shortname = course["shortname"] if course else f"course-{args.course_id}"

    sections = get_contents(client, args.course_id)
    db.save_modules(connection, args.course_id, sections)

    results = download_course(
        client,
        args.course_id,
        shortname,
        limit=args.limit,
        connection=connection,
        force=args.force,
        sections=sections,
    )

    downloaded = skipped = failed = 0
    for item in results:
        module = item["module"]
        if item["error"]:
            failed += 1
            print(f'  GAGAL  {module["name"][:55]}: {item["error"]}')
        if item["skipped"]:
            skipped += 1
        elif item["saved"]:
            downloaded += 1
        changed_paths = {path for path, _ in item.get(
            "changed", [] if item["skipped"] else item["saved"])}
        for path, size in item["saved"]:
            exists = connection.execute(
                "SELECT 1 FROM files WHERE module_id = ? AND filename = ?",
                (module["id"], path.name),
            ).fetchone()
            if path in changed_paths or not exists or args.force:
                db.record_file(connection, module["id"], args.course_id, path.name, path, size)
            status = "OK" if path in changed_paths else "SAMA"
            print(f"  {status:<6} {path.name[:55]}  ({size:,}b)")

    print(f"\ndownload: {downloaded}, skip: {skipped}, gagal: {failed}")
    total = sum(module["type"] in {"resource", "folder"}
                for section in sections for module in section["modules"])
    if len(results) < total:
        print(f"Belum lengkap: diperiksa {len(results)} dari {total} modul (--limit).")
    connection.close()


def cmd_index(client, args):
    connection = db.connect()
    rows = connection.execute("SELECT * FROM files").fetchall()

    indexed = skipped = failed = 0
    for row in rows:
        path = Path(row["path"])
        if not path.exists():
            skipped += 1
            continue

        # Course sering punya file yang sama diupload berkali-kali dengan
        # module_id beda. Hash isinya biar cuma di-index sekali.
        digest = hashlib.sha1(path.read_bytes()).hexdigest()
        if db.already_indexed(connection, digest):
            skipped += 1
            continue

        try:
            markdown = extract_markdown(path)
        except Exception as error:
            failed += 1
            print(f'  GAGAL  {path.name[:55]}: {type(error).__name__}: {error}')
            continue
        if markdown is None:
            skipped += 1
            continue

        text_path = path.with_suffix(path.suffix + ".md")
        text_path.write_text(markdown, encoding="utf-8")
        db.record_file(
            connection,
            row["module_id"],
            row["course_id"],
            row["filename"],
            path,
            row["size"],
            digest,
            text_path,
        )
        db.index_doc(connection, row["course_id"], row["module_id"], row["filename"], markdown)
        indexed += 1
        print(f"  OK     {path.name[:55]}  ({len(markdown):,} char)")

    print(f"\nindex: {indexed}, skip: {skipped}, gagal: {failed}")


def cmd_search(client, args):
    connection = db.connect()
    rows = db.search(connection, args.query, args.limit)
    if not rows:
        print("nggak ada hasil")
        return
    for row in rows:
        snippet = " ".join(row["snippet"].split())
        print(f'[{row["course_id"]}] {row["filename"]}')
        print(f"    {snippet}")


def cmd_stats(client, args):
    connection = db.connect()
    for key, value in db.stats(connection).items():
        print(f"  {key:10} {value}")


COMMANDS = {
    "courses": cmd_courses,
    "contents": cmd_contents,
    "get": cmd_get,
    "deadlines": cmd_deadlines,
    "assignments": cmd_assignments,
    "forums": cmd_forums,
    "sync": cmd_sync,
    "index": cmd_index,
    "search": cmd_search,
    "stats": cmd_stats,
}


def main():
    parser = argparse.ArgumentParser(prog="cli.py", description="Elearn CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    courses = sub.add_parser("courses", help="daftar matkul")
    courses.add_argument(
        "--verify", action="store_true", help="cek tiap matkul bisa dibuka (lebih lambat)"
    )

    contents = sub.add_parser("contents", help="isi satu matkul")
    contents.add_argument("course_id", type=int)

    get = sub.add_parser("get", help="download satu modul")
    get.add_argument("module_id", type=int)
    get.add_argument("--type", default="resource", help="tipe modul (default: resource)")
    get.add_argument("--subdir", default="", help="subfolder di dalam download/")

    deadlines = sub.add_parser("deadlines", help="deadline yang mau datang")
    deadlines.add_argument("--days", type=int, default=30, help="jangkauan hari (default: 30)")

    assignments = sub.add_parser("assignments", help="rekap minggu ini atau tugas satu matkul")
    assignments.add_argument("course_id", type=int, nargs="?")
    assignments.add_argument("--this-week", action="store_true", help="rekap mingguan zona Jakarta")

    forums = sub.add_parser("forums", help="diskusi forum satu matkul")
    forums.add_argument("course_id", type=int)

    sync = sub.add_parser("sync", help="download semua materi satu matkul")
    sync.add_argument("course_id", type=int)
    sync.add_argument("--limit", type=int, default=None, help="batasi modul yang diperiksa")
    sync.add_argument("--force", action="store_true", help="daftarkan ulang file untuk index")

    sub.add_parser("index", help="ekstrak teks + index semua file yang udah di-download")

    search = sub.add_parser("search", help="cari di teks materi")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=20)

    sub.add_parser("stats", help="isi database")

    args = parser.parse_args()

    try:
        client = get_client() if args.command in NEEDS_CLIENT else None
        COMMANDS[args.command](client, args)
        return 0
    except (LoginError, ValueError) as error:
        print(f"Gagal: {error}", file=sys.stderr)
        return 1
    except requests.HTTPError as error:
        print(f"Gagal: HTTP {error.response.status_code} - {error.request.url}", file=sys.stderr)
        return 1
    except requests.RequestException as error:
        print(f"Gagal: koneksi ke server bermasalah ({type(error).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
