"""A localhost file server for the browser checks, in a thread of the calling script.

`python -m http.server` accepts only 5 waiting connections. A page that loads many small
modules at once (the vendored `yaml`) then gets a connection reset now and then, which
shows up as a failed module block. This server queues 128.
"""
import functools
import http.server
import threading


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D401 — no request log on stderr
        pass


class _Server(http.server.ThreadingHTTPServer):
    request_queue_size = 128
    daemon_threads = True


def serve(directory, port):
    """Serve `directory` on 127.0.0.1:`port`. Returns the server; call .shutdown() to end."""
    srv = _Server(('127.0.0.1', port), functools.partial(_Quiet, directory=directory))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
