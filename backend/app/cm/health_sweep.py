"""Phase 9: the Health Centre's live indicators, measured every five minutes, and the alerts they raise. The decisions are in health_rules.py; this file only
measures (the SQL in `gather`, the resources of the server, the pacer's and the AI gateway's counters in the key-value store, the webhook) and applies the findings:
each one is raised (a repeat is grouped into the open alert) and every alert of the catalogue that the numbers no longer show is resolved, so a problem that went away
closes itself."""
from __future__ import annotations

import os
import shutil
import time
from datetime import datetime, timedelta

from app.cm import health_rules as HR
from app.cm import pacing

AI_STAT_NAMES = ("calls", "errors", "quota", "slow")


def resources() -> dict:
    """Disk, memory and load of the machine the worker runs on. Anything that cannot be read is simply left out (nothing is raised for what was not measured)."""
    out: dict = {}
    try:
        du = shutil.disk_usage("/")
        out["disk_free_pct"] = 100.0 * du.free / du.total
    except OSError:
        pass
    try:
        info = {}
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, _, v = line.partition(":")
                info[k] = int(v.split()[0])
        if info.get("MemTotal"):
            out["memory_free_pct"] = 100.0 * info.get("MemAvailable", info.get("MemFree", 0)) / info["MemTotal"]
    except (OSError, ValueError, IndexError):
        pass
    try:
        out["load_per_cpu"] = os.getloadavg()[0] / max(1, os.cpu_count() or 1)
    except (OSError, AttributeError):
        pass
    return out


async def ai_stats(kv, now: float | None = None, hours: int = 1) -> dict[str, int]:
    now = time.time() if now is None else now
    out = {n: 0 for n in AI_STAT_NAMES}
    for back in range(max(1, hours)):
        for n in AI_STAT_NAMES:
            try:
                out[n] += int(await kv.get(f"cm:ai:{int(now // 3600) - back}:{n}") or 0)
            except Exception:  # noqa: BLE001
                pass
    return out


async def webhook_view(gw, now: datetime) -> dict | None:
    try:
        wh = await gw.webhook_info()
    except Exception:  # noqa: BLE001  Telegram unreachable: nothing to say about the webhook
        return None
    last = wh.get("last_error_date")
    return {"url": wh.get("url"), "pending_update_count": wh.get("pending_update_count", 0), "last_error_message": wh.get("last_error_message"),
            "recent_error": bool(last) and (now.timestamp() - float(last)) < 3600}


def apply(repo, findings: list[HR.Finding], now: datetime) -> dict[str, int]:
    """Raise every finding; resolve every open alert of the catalogue that is not among them. `repo` needs alert(), open_owned() and resolve()."""
    wanted = {(f.type, f.chat_id) for f in findings}
    for f in findings:
        repo.alert(f.severity, f.type, f.chat_id, f.message)
    resolved = 0
    for typ, chat in repo.open_owned(sorted(HR.OWNED)):
        if (typ, chat) not in wanted:
            repo.resolve(typ, chat, "Resolved automatically: the Health Centre no longer sees this problem.")
            resolved += 1
    return {"raised": len(findings), "resolved": resolved}


async def run(repo, gw, kv, now: datetime) -> dict[str, int]:
    ind = repo.gather(now)
    ind.update(resources())
    ind["telegram"] = await pacing.read_stats(kv, now.timestamp(), hours=1)
    ind["ai"] = await ai_stats(kv, now.timestamp(), hours=1)
    pacer = getattr(gw, "pacer", None)
    ind["pacing_degraded"] = bool(pacer is not None and pacer.degraded)
    wh = await webhook_view(gw, now)
    if wh is not None:
        ind["webhook"] = wh
    if hasattr(repo, "save_snapshot"):                          # the Health page shows what was measured, so the web process needs it
        try:
            repo.save_snapshot(ind, now)
        except Exception:  # noqa: BLE001  a snapshot that cannot be saved must never stop the alerts
            pass
    return apply(repo, HR.evaluate(ind), now)
