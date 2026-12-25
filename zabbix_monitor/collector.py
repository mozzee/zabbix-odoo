"""Builds the document that Zabbix reads."""
import logging
import time
from datetime import timedelta

import psutil

from odoo import fields
from odoo.release import version
from odoo.tools import config

from . import stats
from .compat import get_param

_logger = logging.getLogger(__name__)


def collect(env):
    started = time.time()
    result, errors = {"version": version}, []
    process = {}
    sections = (
        ("process", lambda: process),
        ("http", lambda: http_metrics(env, process)),
        ("cron", lambda: cron_metrics(env)),
        ("mail", lambda: mail_metrics(env)),
        ("users", lambda: user_metrics(env)),
        ("modules", lambda: module_metrics(env)),
        ("queue", lambda: queue_metrics(env)),
        ("subscription", lambda: subscription_metrics(env)),
    )
    try:
        process.update(process_metrics())
    except Exception as exc:
        errors.append("process: %s" % exc)
    for name, build in sections:
        # One failing section must not hide the others.
        try:
            with env.cr.savepoint():
                value = build()
            if value is not None:
                result[name] = value
        except Exception as exc:
            _logger.info("Zabbix metrics: section %s failed", name, exc_info=True)
            errors.append("%s: %s: %s" % (name, type(exc).__name__, exc))
    result["errors"] = "; ".join(errors)[:500]
    result["duration"] = round(time.time() - started, 3)
    return result

# ---------------------------------------------------------------- server


def accept_queue(port):
    """Connections waiting in the kernel for a free worker (Linux only)."""
    queue = None
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(path) as handle:
                lines = handle.read().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            cols = line.split()
            if cols[3] == "0A" and int(cols[1].rsplit(":", 1)[1], 16) == port:
                queue = (queue or 0) + int(cols[4].split(":")[1], 16)
    return queue


def process_metrics():
    configured = config["workers"] or 0
    me = psutil.Process()
    # With workers, this code runs in a child of the main Odoo process.
    main = (me.parent() or me) if configured else me
    family, titles = [main], []
    if configured:
        for child in main.children():
            try:
                titles.append(" ".join(child.cmdline()))
                family.append(child)
            except psutil.Error:
                continue
    memory = []
    for proc in family:
        try:
            memory.append(proc.memory_info().rss)
        except psutil.Error:
            continue
    http = sum("WorkerHTTP" in title for title in titles)
    if configured and not http:         # setproctitle is not installed
        http = min(max(len(titles) - (config["max_cron_threads"] or 0) - 1, 0), configured)
    out = {
        "uptime": max(0, int(time.time() - main.create_time())),
        "started": main.create_time(),
        "workers_configured": configured,
        "workers_running": http,
        "rss_total": sum(memory),
        "rss_max": max(memory, default=0),
    }
    queue = accept_queue(int(config["http_port"] or 8069))
    if queue is not None:
        out["accept_queue"] = queue
    return out


def percentile(hist, total, share):
    seen = 0
    for index, count in enumerate(hist):
        seen += count
        if seen >= share * total:
            return round(stats.BOUNDS[index], 3)
    return 0


def http_metrics(env, process):
    counters, texts, created, minutes, running = stats.snapshot(
        env.cr.dbname, process.get("started", 0))
    now = time.time()
    current = int(now // 60)
    recent = [m for m in minutes if 0 <= current - m[0] <= stats.WINDOW]
    total = sum(m[1] for m in recent)
    busy, sql = sum(m[2] for m in recent), sum(m[3] for m in recent)
    hist = [sum(m[6 + i] for m in recent) for i in range(len(stats.BOUNDS))]
    worst = max(recent, key=lambda m: m[4], default=None)
    oldest = max(running, default=(0, ""))
    longest = worst[4] if worst else 0
    out = {
        "counters": counters, **texts,
        "avg": round(busy / total, 3) if total else 0,
        "p50": round(min(percentile(hist, total, 0.50), longest), 3) if total else 0,
        "p95": round(min(percentile(hist, total, 0.95), longest), 3) if total else 0,
        "max": round(longest, 3),
        "slowest": "%.2f s %s" % (worst[4], stats.unpack_text(worst[5])) if worst else "",
        "sql_share": round(100 * sql / busy, 1) if busy else 0,
        "running": len(running),
        "longest": round(oldest[0], 1),
        "longest_path": oldest[1],
    }
    span = now - max((current - stats.WINDOW) * 60, created, process.get("started", 0))
    if process.get("workers_configured") and span >= 60:
        share = 100 * busy / (span * process["workers_configured"])
        out["workers_busy"] = round(min(share, 100), 1)
    return out

# ---------------------------------------------------------------- business side, through the ORM


def seconds_since(moment, now):
    return max(0, int((now - moment).total_seconds())) if moment else 0


def cron_metrics(env):
    model = env["ir.cron"].with_context(active_test=False, lang="en_US")
    now, jobs = fields.Datetime.now(), []
    has_failures = "failure_count" in model._fields
    for cron in model.search([], order="id"):
        runs = cron.active and ("numbercall" not in model._fields or cron.numbercall)
        jobs.append({
            "id": cron.id, "name": cron.cron_name or cron.display_name,
            "active": int(cron.active),
            "failures": cron.failure_count if has_failures else 0,
            "overdue": seconds_since(cron.nextcall, now) if runs else 0,
        })
    late = [job for job in jobs if job["overdue"]]
    worst = max(late, key=lambda job: job["overdue"], default={"overdue": 0, "name": ""})
    return {
        "jobs": jobs, "active": sum(job["active"] for job in jobs),
        "overdue": len(late), "overdue_max": worst["overdue"], "overdue_name": worst["name"],
        "failing": sum(1 for job in jobs if job["failures"]),
        "stores_failures": int(has_failures),
    }


def mail_metrics(env):
    if "mail.mail" not in env:
        return None
    model, now = env["mail.mail"], fields.Datetime.now()
    due = [("state", "=", "outgoing"),
           "|", ("scheduled_date", "=", False), ("scheduled_date", "<=", now)]
    oldest = 0
    for order, field in (("create_date", "create_date"), ("scheduled_date", "scheduled_date")):
        extra = [("scheduled_date", "=" if order == "create_date" else "!=", False)]
        mail = model.search(due + extra, order=order, limit=1)
        oldest = max(oldest, seconds_since(mail[field] or None, now))
    failed = [("state", "=", "exception")]
    return {
        "outgoing": model.search_count(due), "oldest": oldest,
        "failed": model.search_count(failed),
        "failed_24h": model.search_count(
            failed + [("write_date", ">", now - timedelta(hours=24))]),
    }


def user_metrics(env):
    now = fields.Datetime.now()
    out = {"internal": env["res.users"].search_count([("share", "=", False)])}
    logins = env["res.users.log"].search([("create_date", ">", now - timedelta(hours=24))])
    out["day"] = len(set(logins.mapped("create_uid.id")))
    for name in ("mail.presence", "bus.presence"):
        if name in env:
            seen = env[name].search([("user_id", "!=", False),
                                     ("last_presence", ">", now - timedelta(minutes=10))])
            out["online"] = len(set(seen.mapped("user_id.id")))
            break
    return out


def module_metrics(env):
    names = env["ir.module.module"].search(
        [("state", "in", ("to install", "to upgrade", "to remove"))], order="name").mapped("name")
    return {"pending": len(names), "pending_names": ", ".join(names)[:500]}


# The next two are lists, so Zabbix only creates their items where they exist.

def queue_metrics(env):
    if "queue.job" not in env:
        return []
    model, now = env["queue.job"], fields.Datetime.now()
    waiting = [("state", "in", ("pending", "enqueued")),
               "|", ("eta", "=", False), ("eta", "<=", now)]
    first = model.search(waiting, order="date_created", limit=1)
    return [{
        "waiting": model.search_count(waiting),
        "started": model.search_count([("state", "=", "started")]),
        "failed": model.search_count([("state", "=", "failed")]),
        "oldest": seconds_since(first.date_created or None, now),
    }]


def subscription_metrics(env):
    value = get_param(env, "database.expiration_date")
    if not value:
        return []
    end = fields.Datetime.to_datetime(value[:19])
    return [{"days": (end - fields.Datetime.now()).days}]
