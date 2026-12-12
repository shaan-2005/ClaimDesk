"""Start all three ClaimDesk services from one command:

    python start.py

  - Backend API  -> http://localhost:8000  (also used by check_practice.py)
  - Customer app -> http://localhost:3000
  - Ops app      -> http://localhost:3001

Everything runs in threads here; Ctrl+C stops all three. The SQLite database
is created and seeded on the first run and is kept across restarts.
"""
import functools
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR / "backend"))

import db          # noqa: E402
import server      # noqa: E402


class NoCacheStaticHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):
        pass  # static file pings would drown out the API log


def static_httpd(port, directory):
    handler = functools.partial(NoCacheStaticHandler, directory=str(directory))
    return ThreadingHTTPServer(("0.0.0.0", port), handler)


def main():
    db.init_db()  # creates + seeds the database on first run, keeps it afterwards
    services = [
        (server.make_httpd(8000), "Backend API", "http://localhost:8000"),
        (static_httpd(3000, APP_DIR / "customer"), "Customer app", "http://localhost:3000"),
        (static_httpd(3001, APP_DIR / "ops"), "Ops app", "http://localhost:3001"),
    ]
    print()
    for httpd, name, url in services:
        print(f"  {name:<14} {url}")
    print("\n  Database:", db.DB_PATH)
    print("  Reset to seed data: the Reset button in the ops app, or POST /api/admin/reset")
    print("\n  Press Ctrl+C to stop all three services.\n")

    import threading
    threads = [threading.Thread(target=httpd.serve_forever, daemon=True)
               for httpd, _, _ in services]
    for t in threads:
        t.start()
    try:
        threads[0].join()
    except KeyboardInterrupt:
        print("\nStopping ClaimDesk.")
        for httpd, _, _ in services:
            httpd.shutdown()


if __name__ == "__main__":
    main()
