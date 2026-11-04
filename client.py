"""HTTP client buat elearning.umn.ac.id.

Bungkus requests.Session dengan tiga hal yang wajib ada:
  - rate limit, karena di depan server ada WAF
  - retry + backoff buat 429/5xx
  - auto re-login sekali kalau sesi mati
"""

import re
import time

import requests

from login import (
    BASE,
    SESSION_FILE,
    TIMEOUT,
    LoginError,
    load_credentials,
    load_session,
    save_json,
    session_login,
)

DELAY = 0.4
MAX_RETRY = 3
RETRY_STATUS = {429, 500, 502, 503, 504}
SESSKEY = re.compile(r'"sesskey":"([^"]+)"')


class ElearnClient:
    def __init__(self, delay=DELAY):
        self.delay = delay
        self.session = load_session()
        self._last_request = 0.0
        self._sesskey = None

    def _throttle(self):
        wait = self.delay - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def _relogin(self):
        username, password = load_credentials()
        self.session = session_login(username, password)
        self._sesskey = None
        save_json(
            SESSION_FILE,
            {"cookies": requests.utils.dict_from_cookiejar(self.session.cookies)},
        )

    @staticmethod
    def _is_login_page(response):
        return "/login/index.php" in response.url and "logintoken" in response.text

    def request(self, method, url, **kwargs):
        if not url.startswith("http"):
            url = BASE + url

        relogged = False
        for attempt in range(MAX_RETRY):
            self._throttle()
            try:
                response = self.session.request(method, url, timeout=TIMEOUT, **kwargs)
            except requests.TooManyRedirects:
                if relogged:
                    raise LoginError("Sesi ditolak server. Login manual: python login.py")
                self._relogin()
                relogged = True
                continue
            except requests.RequestException:
                # Timeout / koneksi putus. Bukan salah kredensial, jadi cukup
                # diulang dengan jeda.
                if attempt == MAX_RETRY - 1:
                    raise
                time.sleep(2**attempt)
                continue

            if self._is_login_page(response):
                if relogged:
                    raise LoginError("Masih dilempar ke halaman login. Cek .env.")
                self._relogin()
                relogged = True
                continue

            if response.status_code in RETRY_STATUS:
                time.sleep(2**attempt)
                continue

            response.raise_for_status()
            return response

        raise LoginError(f"Gagal setelah {MAX_RETRY} percobaan: {url}")

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)

    def sesskey(self):
        """Token CSRF buat endpoint AJAX. Di-cache per sesi."""
        if self._sesskey is None:
            response = self.get("/my/courses.php")
            match = SESSKEY.search(response.text)
            if not match:
                raise LoginError("sesskey nggak ketemu di halaman. Sesi mungkin rusak.")
            self._sesskey = match.group(1)
        return self._sesskey

    def ajax(self, method, args):
        """Panggil satu method AJAX Moodle, balikin isi `data`-nya."""
        payload = [{"index": 0, "methodname": method, "args": args}]
        response = self.post(f"/lib/ajax/service.php?sesskey={self.sesskey()}", json=payload)
        data = response.json()

        if not data or data[0].get("error"):
            raise LoginError(
                f"AJAX {method} gagal: {data[0].get('error') if data else 'respons kosong'}"
            )
        return data[0]["data"]


def get_client(delay=DELAY):
    return ElearnClient(delay=delay)
