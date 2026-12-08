"""Track the practice tabs belonging to an automatically launched local server."""

from threading import Event, Lock, Timer, current_thread


class PageSessions:
    def __init__(self, shutdown, *, first_page_timeout=30, grace=4, heartbeat=1):
        self._shutdown = shutdown
        self._first_page_timeout = first_page_timeout
        self._grace = grace
        self._heartbeat = heartbeat
        self._lock = Lock()
        self._closed = Event()
        self._clients = 0
        self._timer = None

    def start(self):
        with self._lock:
            if not self._closed.is_set() and not self._clients and self._timer is None:
                self._arm_timer(self._first_page_timeout)

    def close(self):
        with self._lock:
            self._closed.set()
            self._cancel_timer()

    def _cancel_timer(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _arm_timer(self, delay):
        self._timer = Timer(delay, self._idle_expired)
        self._timer.daemon = True
        self._timer.start()

    def _idle_expired(self):
        with self._lock:
            if self._timer is not current_thread() or self._clients:
                return
            self._timer = None
            self._closed.set()
        self._shutdown()

    def stream(self, handler):
        with self._lock:
            registered = not self._closed.is_set()
            if registered:
                self._cancel_timer()
                self._clients += 1

        try:
            if not registered:
                # HTTP 204 tells EventSource to stop reconnecting.
                handler.send_response(204)
                handler.end_headers()
                return
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.send_header("Cross-Origin-Resource-Policy", "same-origin")
            handler.end_headers()
            while not self._closed.is_set():
                handler.wfile.write(b": heartbeat\n\n")
                handler.wfile.flush()
                self._closed.wait(self._heartbeat)
        except OSError:
            # The next heartbeat detects the socket closed when its tab went away.
            pass
        finally:
            if registered:
                with self._lock:
                    self._clients -= 1
                    if self._clients == 0 and not self._closed.is_set():
                        self._arm_timer(self._grace)
