"""Login ke elearning.umn.ac.id (Moodle UMN).

Dua jalur login:
  session (default) - form login biasa, hasilnya cookie MoodleSession.
  token   (--token) - Web Services resmi, service `moodle_mobile_app`.
                      Di UMN service-nya disabled, jadi ini cuma disiapin
                      buat kalau suatu saat admin ngaktifin.

Contoh:
    python login.py --probe      cek halaman login, tanpa kredensial
    python login.py              login via form -> .session.json
    python login.py --token      login via Web Services -> .token.json
    python login.py --whoami     cek sesi/token yang udah tersimpen
"""

import argparse
import json
import os
import re
import sys
from http.cookiejar import Cookie
from pathlib import Path

import requests

BASE = "https://elearning.umn.ac.id"
HERE = Path(__file__).resolve().parent
TOKEN_FILE = HERE / ".token.json"
SESSION_FILE = HERE / ".session.json"
TIMEOUT = 30
USER_AGENT = "umn-elearn-client/0.1"


class LoginError(RuntimeError):
    """Login gagal karena alasan yang bisa dijelasin ke user."""


def load_credentials():
    """Ambil kredensial dari .env atau environment variable."""
    try:
        from dotenv import load_dotenv

        load_dotenv(HERE / ".env")
    except ImportError:
        pass

    username = os.getenv("ELEARN_USERNAME", "").strip()
    password = os.getenv("ELEARN_PASSWORD", "")
    if not username or not password:
        raise LoginError(
            "ELEARN_USERNAME / ELEARN_PASSWORD belum diisi.\n"
            "  copy .env.example .env  lalu isi dua-duanya."
        )
    return username, password


def load_session():
    """Bikin requests.Session dari cookie yang udah tersimpen."""
    cookies = json.loads(SESSION_FILE.read_text(encoding="utf-8"))["cookies"]
    session = requests.Session()
    if isinstance(cookies, dict):
        # Format lama kehilangan domain: batasi ke LMS dan HTTPS saat dimuat.
        for name, value in cookies.items():
            session.cookies.set(name, value, domain="elearning.umn.ac.id", path="/", secure=True)
    else:
        for attributes in cookies:
            cookie = Cookie(**attributes)
            if not cookie.domain:
                raise LoginError("Cookie tanpa domain. Login ulang: python login.py")
            session.cookies.set_cookie(cookie)
    session.headers["User-Agent"] = USER_AGENT
    return session


def save_session(session):
    cookies = []
    for cookie in session.cookies:
        attributes = vars(cookie).copy()
        attributes["rest"] = attributes.pop("_rest")
        cookies.append(attributes)
    save_json(SESSION_FILE, {"cookies": cookies})


def call_ws(token, function, **params):
    """Panggil satu fungsi Web Services Moodle.

    Moodle balikin HTTP 200 walaupun error, jadi status code nggak cukup:
    error dideteksi dari key `exception` di body.
    """
    payload = {
        "wstoken": token,
        "moodlewsrestformat": "json",
        "wsfunction": function,
    }
    payload.update(params)

    response = requests.post(
        f"{BASE}/webservice/rest/server.php",
        data=payload,
        headers={"User-Agent": USER_AGENT},
        timeout=TIMEOUT,
    )
    response.raise_for_status()

    try:
        data = response.json()
    except ValueError:
        raise LoginError(f"Respons bukan JSON: {response.text[:200]}")

    if isinstance(data, dict) and data.get("exception"):
        raise LoginError(f"{data.get('errorcode')}: {data.get('message')}")
    return data


def token_login(username, password):
    """Tukar username/password jadi token Web Services."""
    response = requests.post(
        f"{BASE}/login/token.php",
        data={
            "username": username,
            "password": password,
            "service": "moodle_mobile_app",
        },
        headers={"User-Agent": USER_AGENT},
        timeout=TIMEOUT,
    )
    response.raise_for_status()

    try:
        data = response.json()
    except ValueError:
        raise LoginError(f"Respons bukan JSON: {response.text[:200]}")

    if "token" not in data:
        raise LoginError(
            f"{data.get('errorcode', 'unknown')}: {data.get('error', data)}"
        )
    return data


def session_login(username, password):
    """Login lewat form HTML, balikin requests.Session yang udah authenticated."""
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT

    page = session.get(f"{BASE}/login/index.php", timeout=TIMEOUT)
    page.raise_for_status()

    match = re.search(r'name="logintoken"\s+value="([^"]+)"', page.text)
    if not match:
        raise LoginError("logintoken nggak ketemu di halaman login.")

    response = session.post(
        f"{BASE}/login/index.php?degree=s1",
        data={
            "logintoken": match.group(1),
            "degree": "s1",
            "username": username,
            "password": password,
        },
        timeout=TIMEOUT,
        allow_redirects=True,
    )
    response.raise_for_status()

    if "loginerrors" in response.text or 'id="login"' in response.text:
        raise LoginError("Username atau password salah.")
    if "logout.php" not in response.text:
        raise LoginError("Login nggak jelas berhasil: nggak ada link logout di halaman tujuan.")

    return session


def probe():
    """Cek halaman login bisa diakses dan form-nya masih bisa diparse."""
    response = requests.get(
        f"{BASE}/login/index.php",
        headers={"User-Agent": USER_AGENT},
        timeout=TIMEOUT,
    )
    response.raise_for_status()

    match = re.search(r'name="logintoken"\s+value="([^"]+)"', response.text)
    print(f"HTTP {response.status_code}, {len(response.text)} bytes")
    if match:
        print(f"logintoken  OK ({match.group(1)[:8]}...)")
    else:
        print("logintoken  TIDAK KETEMU - form login mungkin berubah")
    print(f"degree=s1   {'OK' if 'name=\"degree\"' in response.text else 'TIDAK KETEMU'}")


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--token", action="store_true", help="login lewat Web Services (butuh service aktif)"
    )
    parser.add_argument(
        "--whoami", action="store_true", help="cek sesi/token yang udah tersimpen"
    )
    parser.add_argument(
        "--probe", action="store_true", help="cek halaman login tanpa kredensial"
    )
    args = parser.parse_args()

    try:
        if args.probe:
            probe()
            return 0

        if args.whoami:
            if TOKEN_FILE.exists():
                token = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))["token"]
                info = call_ws(token, "core_webservice_get_site_info")
                print(f"{info.get('fullname')} (@{info.get('username')}) - userid {info.get('userid')}")
                return 0
            if SESSION_FILE.exists():
                # /my/ redirect ke /dashboard buat semua orang, jadi nggak bisa
                # dipakai buat ngecek auth. /dashboard yang beneran ngecek.
                try:
                    response = load_session().get(f"{BASE}/dashboard", timeout=TIMEOUT)
                except requests.TooManyRedirects:
                    raise LoginError("Cookie udah nggak valid (redirect loop ke login). Login ulang.")
                if "logout.php" not in response.text:
                    raise LoginError("Cookie udah nggak valid. Login ulang.")
                print(f"Session masih valid (dashboard kebuka, {len(response.text)} bytes).")
                return 0
            raise LoginError("Belum ada .session.json atau .token.json. Jalanin `python login.py` dulu.")

        username, password = load_credentials()

        if args.token:
            data = token_login(username, password)
            save_json(TOKEN_FILE, data)

            info = call_ws(data["token"], "core_webservice_get_site_info")
            print(f"Login OK: {info.get('fullname')} (@{info.get('username')}) - userid {info.get('userid')}")
            print(f"Token disimpen di {TOKEN_FILE.name}")
            return 0

        session = session_login(username, password)
        save_session(session)
        print(f"Login session OK. Cookie disimpen di {SESSION_FILE.name}")
        return 0

    except LoginError as error:
        print(f"Gagal: {error}", file=sys.stderr)
        return 1
    except requests.RequestException as error:
        print(f"Network error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
