# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- Parser deadline mendukung akhiran zona waktu Moodle seperti `UTC+0700`;
  tanggal dikonversi ke Asia/Jakarta untuk rekap mingguan.
- Cookie sesi mempertahankan atribut; sesi format lama dibatasi ke LMS/HTTPS.
- Download diisolasi per modul dan file folder dibedakan berdasarkan URL.
- Sync memeriksa isi remote meskipun file lokal sudah tersedia; limit membatasi
  jumlah modul yang diperiksa, termasuk yang tidak berubah.
- Perubahan file menyimpan versi lama sebelum penggantian atomik; folder yang
  gagal sebagian tetap melaporkan dan menyimpan lampiran yang berhasil.
- MCP menyimpan metadata matkul/modul dan memperbaiki asal matkul di cache.
- Error ekstraksi dilaporkan; sync mencoba ulang ekstraksi file tersimpan.
- Pencarian dengan tanda kutip tidak lagi gagal pada fallback FTS5.

### Added

- `read_material` untuk membaca Markdown panjang secara bertahap.
- Opsi `force` pada `sync_course` untuk refresh manual.
- Tes regresi offline dengan `unittest`, tanpa dependency tambahan.
- Rekap tugas mingguan Asia/Jakarta melalui `get_assignments()` dan CLI
  `assignments`, dengan status belum dikumpulkan, overdue, unknown, dan kegagalan
  per matkul. Daftar tugas per matkul tetap tersedia.
- Sync MCP memeriksa semua modul secara default dan melaporkan cakupan parsial.
- Tes parser tugas serta alur MCP, refresh, dan keamanan versi file.

## Rencana (belum diimplementasikan)

### Added

- Kurangi transfer file dengan validator perubahan server yang terverifikasi,
  tanpa menggabungkan materi berbeda berdasarkan nama saja.
- Dukungan arsip `.zip` dan format lama `.doc` / `.ppt`.
- Nilai di `assignments`, bukan cuma status submit.
- Perluas fixture HTML ke parser course dan forum.

### Changed

- `pdfplumber` buat tabel PDF, karena `pymupdf4llm` lemah di dokumen berlayout
  form seperti RPKPS.
- Output CLI bisa `--json`, biar bisa dipipe ke tool lain.

## [1.0.0] - 2026-11-05

Rilis pertama. Client lengkap buat `elearning.umn.ac.id` plus MCP server.

### Added

**Auth**

- Login lewat form Moodle: ambil `logintoken` (CSRF), POST kredensial,
  simpen cookie `MoodleSession` ke `.session.json`.
- Auto re-login sekali kalau sesi ditolak server, kredensial dibaca dari `.env`.
- `--probe` buat cek halaman login masih bisa diparse, `--whoami` buat cek sesi.

**Daftar matkul**

- `list_courses()` lewat AJAX `core_course_get_enrolled_courses_by_timeline_classification`.
  Ini sumber otoritatif — HTML cuma nampilin N matkul terakhir diakses.
- Fallback ke gabungan 4 halaman HTML kalau AJAX gagal.
- `courses --verify` buat cek tiap matkul beneran bisa dibuka.

**Isi matkul**

- `get_contents()` parse `li.section` -> `li.activity[data-id]` pakai BeautifulSoup.
- Bersihin `.sectionbadges` (badge "Highlighted"/"Hidden") dan `.accesshide`
  dari nama section dan modul.

**Download**

- `download_module()` buat `resource` (satu file) dan `folder` (semua file
  di dalamnya). Tipe lain ditolak dengan pesan jelas.
- Nama file dari header `Content-Disposition`, disanitasi buat Windows.
- `download_course()` incremental: skip file yang udah ada di db dan di disk.
- Struktur `download/<shortname>/<section>/`.

**Ekstraksi Markdown**

- PDF lewat `pymupdf4llm` dengan `use_ocr=False` — 4,1 detik vs 17 detik,
  hasil sama. OCR cuma dipakai kalau hasilnya kosong (tanda PDF hasil scan).
- DOCX lewat `python-docx`: heading dari style, list, tabel.
- PPTX lewat `python-pptx`: `## Slide N: judul` + isi tiap slide.
- XLSX lewat `openpyxl`: `## NamaSheet` + tabel per sheet, kolom kosong dipotong.
- CSV jadi tabel Markdown, TXT/MD diteruskan apa adanya.

**Index dan pencarian**

- SQLite dengan FTS5. Tabel `courses`, `modules`, `files`, dan virtual table `docs`.
- Dedup isi file pakai sha1, biar file identik yang diupload berkali-kali
  cuma masuk index sekali.
- `search` balikin snippet di sekitar kata yang cocok, dengan fallback ke
  frasa biasa kalau query-nya sintaks FTS5 nggak valid.

**Aktivitas kuliah**

- `deadlines` lewat AJAX `core_calendar_get_action_events_by_timesort`.
- `assignments` dari tabel `/mod/assign/index.php`, dikelompokin biar duplikat
  nggak banjirin output.
- `forums` parse `tr.discussion`, ambil subject, author, dan jumlah balasan.

**MCP server**

- 7 tool: `list_courses`, `list_materials`, `fetch_material`, `search_materials`,
  `get_deadlines`, `get_assignments`, `sync_course`.
- Transport stdio, `--check` buat lihat daftar tool tanpa jalanin server.
- Isi Markdown dipotong `ELEARN_MAX_CHARS` (default 20000) biar nggak banjirin
  context window; field `truncated` nandain kalau kepotong.

**HTTP client**

- Rate limit 400 ms antar request.
- Retry 3x dengan exponential backoff buat 429/5xx dan timeout jaringan.
- Cache `sesskey` per sesi.

### Fixed

- `download_module` hardcoded ke `/mod/resource/`, bikin semua tipe lain kena 404.
- Exception di tool MCP bikin koneksi hang, bukan balikin error — semua tool
  sekarang dibungkus `safe_tool`.
- `formattedtime` dari kalender berisi markup HTML, bikin output CLI jadi
  HTML mentah.
- `ReadTimeout` bocor sebagai traceback karena cuma `HTTPError` yang ditangkap.
- Nama section kena badge "Highlighted" dari `.sectionbadges`.
- `except Exception: continue` di kode awal nelen kegagalan diam-diam, bikin
  course yang gagal kelihatan seperti hilang.
- Karakter `»` (U+00BB) jadi `�` di konsol Windows.
- `fetch_material` index tanpa cek sha1, bikin hasil search dobel.

### Security

- `.env`, `.session.json`, `.token.json`, `elearn.db`, `download/` masuk `.gitignore`.
- Password cuma ada di `.env` — nggak masuk kode, nggak di-print, nggak disimpen
  di `.session.json`.
- Semua request ke server read-only, kecuali login.

[Unreleased]: https://github.com/ChrisZo11/elearn/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/ChrisZo11/elearn/releases/tag/v1.0.0
