"""Download materi dari elearning."""

import hashlib
import html
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import unquote

DOWNLOAD_DIR = Path(__file__).resolve().parent / "download"

ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
PLUGINFILE = re.compile(r'https://elearning\.umn\.ac\.id/pluginfile\.php/[^"\'<> ]+')

# Cuma dua tipe ini yang isinya file beneran. Sisanya (url, page, assign,
# forum, quiz, zoom) halaman HTML atau aktivitas, bukan lampiran.
FILE_TYPES = {"resource", "folder"}


def safe_name(name, fallback="file"):
    """Bersihin nama file dari karakter yang ilegal di Windows."""
    cleaned = ILLEGAL.sub("_", name).strip().rstrip(".")
    return cleaned or fallback


def _filename(response):
    disposition = response.headers.get("Content-Disposition", "")
    match = re.search(r'filename="([^"]+)"', disposition)
    if match:
        return match.group(1)
    return unquote(response.url.rsplit("/", 1)[-1].split("?")[0])


def _bounded(path):
    path = path.resolve()
    if not path.is_relative_to(DOWNLOAD_DIR.resolve()):
        raise ValueError("path harus berada di dalam download/")
    return path


def _atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".download-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _save(response, target_dir, prefix=""):
    path = _bounded(target_dir / (prefix + safe_name(_filename(response))))
    content = response.content
    if path.exists():
        previous = path.read_bytes()
        if previous == content:
            return path, len(content)
        # Archive before replacement; content hashes make retries reuse the same old copy.
        history = _bounded(
            target_dir / ".versions" / hashlib.sha256(path.name.encode()).hexdigest()
            / (hashlib.sha256(previous).hexdigest() + path.suffix[:20])
        )
        if history.exists():
            if history.read_bytes() != previous:
                raise ValueError(f"arsip versi tidak cocok: {history}")
        else:
            _atomic_write(history, previous)
    _atomic_write(path, content)
    return path, len(content)


class DownloadError(Exception):
    """Folder gagal sebagian; lampiran yang berhasil tetap tersedia."""

    def __init__(self, errors, saved):
        super().__init__("; ".join(str(error) for error in errors))
        self.saved = saved


def download_module(client, module_id, modtype="resource", subdir=""):
    """Download satu modul. Balikin list of (path, ukuran).

    resource -> satu file. folder -> semua file di dalamnya.
    Byte yang sama tidak ditulis ulang; versi lama diarsipkan sebelum diganti.
    Tipe lain ditolak dengan pesan jelas, bukan gagal diam-diam.
    """
    if modtype not in FILE_TYPES:
        raise ValueError(
            f"modul {module_id} bertipe '{modtype}', bukan file. "
            f"Yang bisa di-download: {', '.join(sorted(FILE_TYPES))}."
        )

    if module_id <= 0:
        raise ValueError("module_id harus positif")
    target_dir = _bounded(DOWNLOAD_DIR / subdir / str(module_id))
    response = client.get(f"/mod/{modtype}/view.php?id={module_id}")

    if modtype == "resource":
        content_type = response.headers.get("Content-Type", "")
        if "text/html" in content_type:
            raise ValueError(
                f"modul {module_id} balikin HTML, bukan file (Content-Type: {content_type})."
            )
        return [_save(response, target_dir)]

    links = sorted(set(html.unescape(link) for link in PLUGINFILE.findall(response.text)))
    if not links:
        raise ValueError(f"folder {module_id} nggak punya file.")
    saved, errors = [], []
    for link in links:
        try:
            attachment = client.get(link)
            if "text/html" in attachment.headers.get("Content-Type", ""):
                raise ValueError(f"lampiran folder {module_id} balikin HTML: {link}")
            saved.append(_save(attachment, target_dir, hashlib.sha256(link.encode()).hexdigest()[:16] + "-"))
        except Exception as error:
            errors.append(error)
    if errors:
        raise DownloadError(errors, saved)
    return saved


def download_course(
    client, course_id, shortname=None, limit=None, connection=None, force=False, sections=None
):
    """Periksa materi remote dan simpan resource + folder dalam satu matkul.

    Balikin list dict: {module, saved, changed, error, skipped}. `saved` berisi
    file terkini, `changed` hanya file baru/berubah; `skipped` berarti semuanya
    terverifikasi sama. `limit` membatasi jumlah modul yang diperiksa remote.
    `connection` dan `force` dipertahankan untuk kompatibilitas; semua pemanggilan
    memeriksa byte remote, dan versi lama selalu diamankan.
    Kalau `sections` dikasih, halaman course nggak di-fetch ulang.
    """
    if limit is not None and limit <= 0:
        raise ValueError("limit harus positif")
    if sections is None:
        from courses import get_contents

        sections = get_contents(client, course_id)

    base = safe_name(shortname or f"course-{course_id}")
    results = []
    attempted = 0

    for section in sections:
        for module in section["modules"]:
            if module["type"] not in FILE_TYPES:
                continue
            if limit is not None and attempted >= limit:
                return results
            attempted += 1
            # shortcut: fetch full bytes until the LMS exposes a trustworthy content validator.
            subdir = f"{base}/{safe_name(section['name'])}"
            saved, changed, error = [], [], None
            before = {}
            try:
                target_dir = _bounded(DOWNLOAD_DIR / subdir / str(module["id"]))
                if target_dir.exists():
                    before = {
                        path: hashlib.sha256(_bounded(path).read_bytes()).digest()
                        for path in target_dir.iterdir() if path.is_file()
                    }
                saved = download_module(client, module["id"], module["type"], subdir)
            except Exception as failure:
                error = failure
                saved = getattr(failure, "saved", [])
            for path, size in saved:
                try:
                    if before.get(path) != hashlib.sha256(path.read_bytes()).digest():
                        changed.append((path, size))
                except OSError as failure:
                    error = DownloadError([error, failure] if error else [failure], saved)
            results.append({
                "module": module, "saved": saved, "changed": changed, "error": error,
                "skipped": error is None and bool(saved) and not changed,
            })

    return results
