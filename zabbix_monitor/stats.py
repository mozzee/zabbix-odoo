"""Counters shared by all Odoo worker processes of one server.

Each database has one small file, mapped into memory by every worker, in
<data_dir>/zabbix_monitor/<host name>/. Counters therefore survive when Odoo
replaces a worker, and nothing is written to the database.

Every public function swallows its own errors. When the file is busy the sample
is dropped, so a request never waits for monitoring.
"""
import contextlib
import logging
import mmap
import os
import re
import socket
import struct
import threading
import time

import psutil
import psycopg2
from werkzeug.exceptions import HTTPException

from odoo import exceptions
from odoo.tools import config

try:
    import fcntl
except ImportError:         # Windows: Odoo runs as a single process there
    fcntl = None

_logger = logging.getLogger(__name__)

COUNTERS = ("requests", "server_error", "slow_requests", "worker_killed", "error", "critical",
            "warning", "login_failed", "pool_full", "db_retry", "cron_failed")
TEXTS = ("last_error", "last_critical", "last_server_error", "last_killed", "last_cron_error")
IGNORED = ("/zabbix_monitor/", "/web/health", "/websocket", "/longpolling", "/web/database/")
SLOW = 5.0                  # seconds
WINDOW = 5                  # full minutes used for response times
# Histogram bounds in seconds, each 12 % above the previous (0.005 s to about 1300 s)
BOUNDS = [0.005 * 1.12 ** i for i in range(111)]
PATH, TEXT = 200, 600       # bytes

MAGIC = b"ZBXODOO2"          # change it together with the layout below
HEAD = struct.Struct("<8sd%dQ" % len(COUNTERS) + "%ds" % TEXT * len(TEXTS))
MINUTE = struct.Struct("<QQddd%ds%dI" % (PATH, len(BOUNDS)))
SLOT = struct.Struct("<Qdd%ds" % PATH)      # pid, process start, request start, path
SLOTS = 256
MINUTES_AT = HEAD.size
RING = WINDOW + 1
SLOTS_AT = MINUTES_AT + RING * MINUTE.size
SIZE = SLOTS_AT + SLOTS * SLOT.size


def pack_text(text, size):
    return text.encode("utf-8", "replace")[:size]


def unpack_text(raw):
    return raw.rstrip(b"\0").decode("utf-8", "ignore")


def describe(cause, *details):
    """One line: cause [detail, detail, time]."""
    when = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    return "%s [%s]" % (" ".join(cause.split())[:300], ", ".join(details + (when,)))


def bucket_of(seconds):
    low, high = 0, len(BOUNDS) - 1
    while low < high:
        mid = (low + high) // 2
        if seconds <= BOUNDS[mid]:
            high = mid
        else:
            low = mid + 1
    return low


class Busy(Exception):
    """The file is locked by another process."""


class Store:
    def __init__(self, dbname):
        folder = os.path.join(config["data_dir"], "zabbix_monitor",
                              re.sub(r"[^\w.-]", "_", socket.gethostname()))
        os.makedirs(folder, mode=0o700, exist_ok=True)
        path = os.path.join(folder, re.sub(r"[^\w.-]", "_", dbname) + ".stats")
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        self.thread_lock = threading.Lock()
        with self.locked():
            if os.fstat(self.fd).st_size != SIZE:
                os.ftruncate(self.fd, 0)
                os.ftruncate(self.fd, SIZE)
            self.map = mmap.mmap(self.fd, SIZE)
            if self.map[:8] != MAGIC:
                self.map[:SIZE] = bytes(SIZE)
                self.write_head([MAGIC, time.time()] + [0] * len(COUNTERS)
                                + [b""] * len(TEXTS))

    @contextlib.contextmanager
    def locked(self):
        if not self.thread_lock.acquire(timeout=0.02):
            raise Busy()
        try:
            if fcntl:
                for attempt in range(20):
                    try:
                        fcntl.lockf(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError:
                        time.sleep(0.001)
                else:
                    raise Busy()
            try:
                yield
            finally:
                if fcntl:
                    fcntl.lockf(self.fd, fcntl.LOCK_UN)
        finally:
            self.thread_lock.release()

    # Call the methods below only inside locked()

    def read_head(self):
        return list(HEAD.unpack_from(self.map, 0))

    def write_head(self, values):
        HEAD.pack_into(self.map, 0, *values)

    def add(self, names, texts=None):
        head = self.read_head()
        for name in names:
            head[2 + COUNTERS.index(name)] += 1
        for name, text in (texts or {}).items():
            head[2 + len(COUNTERS) + TEXTS.index(name)] = pack_text(text, TEXT)
        self.write_head(head)

    def add_request(self, seconds, sql, path):
        minute = int(time.time() // 60)
        at = MINUTES_AT + (minute % RING) * MINUTE.size
        row = list(MINUTE.unpack_from(self.map, at))
        if row[0] != minute:
            row = [minute, 0, 0.0, 0.0, 0.0, b""] + [0] * len(BOUNDS)
        row[1] += 1
        row[2] += seconds
        row[3] += sql
        if seconds > row[4]:
            row[4], row[5] = seconds, pack_text(path, PATH)
        row[6 + bucket_of(seconds)] += 1
        MINUTE.pack_into(self.map, at, *row)

    def take_slot(self, path):
        for index in range(SLOTS):
            at = SLOTS_AT + index * SLOT.size
            if not struct.unpack_from("<Q", self.map, at)[0]:
                SLOT.pack_into(self.map, at, os.getpid(), process_start(), time.time(),
                               pack_text(path, PATH))
                return at
        return None

    def free_slot(self, at):
        self.map[at:at + SLOT.size] = bytes(SLOT.size)


_stores = {}
_watched = set()
_start = {}


def process_start():
    pid = os.getpid()
    if pid not in _start:
        _start.clear()
        _start[pid] = psutil.Process(pid).create_time()
    return _start[pid]


def _after_fork():
    # A lock held by another thread at fork time would stay locked forever.
    for store in _stores.values():
        store.thread_lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


def get_store(dbname):
    if dbname not in _stores:
        _stores[dbname] = Store(dbname)
    return _stores[dbname]


def watch(dbname):
    """Called when the registry of a database with this add-on is ready."""
    _watched.add(dbname)
    root = logging.getLogger()
    if not any(isinstance(h, LogCounter) for h in root.handlers):
        root.addHandler(LogCounter())


# ---------------------------------------------------------------- requests


def request_start(request):
    try:
        path = request.httprequest.path
        dbname = request.db
        if path.startswith(IGNORED) or not dbname:
            return None
        store = get_store(dbname)
        thread = threading.current_thread()
        ticket = {"store": store, "path": path, "slot": None, "t0": time.monotonic(),
                  "sql0": getattr(thread, "query_time", 0.0) or 0.0}
        with contextlib.suppress(Busy), store.locked():
            ticket["slot"] = store.take_slot(path)
        return ticket
    except Exception:
        _logger.debug("request not measured", exc_info=True)
        return None


def is_server_error(exc):
    if isinstance(exc, HTTPException):
        return (exc.code or 0) >= 500
    # Messages for the user, and conflicts that Odoo retries by itself
    expected = (exceptions.UserError, exceptions.RedirectWarning,
                psycopg2.OperationalError, psycopg2.IntegrityError)
    return not isinstance(exc, expected) and "SessionExpired" not in type(exc).__name__


def request_end(ticket, status=200, error=None):
    if not ticket:
        return
    try:
        seconds = time.monotonic() - ticket["t0"]
        sql = (getattr(threading.current_thread(), "query_time", 0.0) or 0.0) - ticket["sql0"]
        names, texts = ["requests"], {}
        if status >= 500 or (error is not None and is_server_error(error)):
            names.append("server_error")
            cause = "HTTP %s" % status if error is None else "%s: %s" % (
                type(error).__name__, error)
            texts["last_server_error"] = describe(cause, ticket["path"][:PATH])
        if seconds > SLOW:
            names.append("slow_requests")
        store = ticket["store"]
        for _attempt in range(5):       # freeing the slot matters more than the sample
            with contextlib.suppress(Busy), store.locked():
                if ticket["slot"] is not None:
                    store.free_slot(ticket["slot"])
                store.add(names, texts)
                store.add_request(seconds, min(max(sql, 0.0), seconds), ticket["path"])
                break
    except Exception:
        _logger.debug("request not measured", exc_info=True)


# ---------------------------------------------------------------- log records


class LogCounter(logging.Handler):
    """Counts log records in memory. The log file itself is never read."""

    def __init__(self):
        super().__init__(level=logging.INFO)
        self.active = threading.local()

    def handle(self, record):
        # No handler lock: Store has its own.
        if getattr(self.active, "on", False):
            return False
        self.active.on = True
        try:
            self.count(record)
        except Exception:       # logging here would loop
            pass
        finally:
            self.active.on = False
        return True

    def count(self, record):
        names, texts = [], {}
        template = str(record.msg)
        if record.levelno < logging.WARNING:
            if template.startswith("Login failed"):
                names.append("login_failed")
            elif "tries left" in template or "maximum number of tries" in template:
                names.append("db_retry")
            if not names:
                return
        else:
            names.append("critical" if record.levelno >= logging.CRITICAL else
                         "error" if record.levelno >= logging.ERROR else "warning")
            message = record.getMessage()
            if (re.match(r"Call from cron .* failed in Job #", message)
                    or re.match(r"Job .* (server action #\d+ failed|timed out)", message)):
                names.append("cron_failed")
                texts["last_cron_error"] = describe(message)
            cause = ""
            if record.exc_info and record.exc_info[1] is not None:
                exc = record.exc_info[1]
                cause = "%s: %s" % (type(exc).__name__, exc)
            if "Connection Pool Is Full" in message + cause:
                names.append("pool_full")
            if record.levelno >= logging.ERROR:
                texts["last_error"] = describe(cause or message, record.name)
            if record.levelno >= logging.CRITICAL:
                texts["last_critical"] = texts["last_error"]
        dbname = getattr(threading.current_thread(), "dbname", None)
        if dbname not in _watched:
            if dbname not in (None, "?") or len(_watched) != 1:
                return
            dbname = next(iter(_watched))
        store = get_store(dbname)
        with contextlib.suppress(Busy), store.locked():
            store.add(names, texts)


# ---------------------------------------------------------------- reading


def is_alive(pid, started):
    try:
        return abs(psutil.Process(pid).create_time() - started) < 1
    except psutil.Error:
        return False


def snapshot(dbname, server_start):
    """Return (counters, texts, minutes, running requests)."""
    store = get_store(dbname)
    for attempt in range(50):
        try:
            with store.locked():
                running = []
                for index in range(SLOTS):
                    at = SLOTS_AT + index * SLOT.size
                    pid, started, begun, path = SLOT.unpack_from(store.map, at)
                    if not pid:
                        continue
                    age, path = time.time() - begun, unpack_text(path)
                    if is_alive(pid, started):
                        running.append((age, path))
                        continue
                    # The process died in the middle of this request.
                    store.free_slot(at)
                    if begun >= server_start:
                        store.add(["worker_killed"], {"last_killed": path})
                head = store.read_head()
                minutes = [MINUTE.unpack_from(store.map, MINUTES_AT + i * MINUTE.size)
                           for i in range(RING)]
            break
        except Busy:
            time.sleep(0.01)
    else:
        raise RuntimeError("statistics file is locked")
    counters = dict(zip(COUNTERS, head[2:2 + len(COUNTERS)]))
    texts = dict(zip(TEXTS, map(unpack_text, head[2 + len(COUNTERS):])))
    return counters, texts, head[1], minutes, running
