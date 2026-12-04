from __future__ import annotations

import os
import platform
import time
from typing import Any, Dict, List

from collections import deque

import psutil

_HISTORY: deque = deque(maxlen=60)
_PREV_NET: Dict[str, Any] = {"t": None, "rx": None, "tx": None}


def _cpu_temp() -> Any:
    try:
        temps = psutil.sensors_temperatures()
        if not temps:
            return None
        for _name, entries in temps.items():
            if entries:
                return round(entries[0].current, 1)
    except Exception:
        return None
    return None


def collect() -> Dict[str, Any]:
    vm = psutil.virtual_memory()
    sw = psutil.swap_memory()
    boot = psutil.boot_time()
    freqs = psutil.cpu_freq()
    per_cpu = psutil.cpu_percent(interval=0.15, percpu=True)
    net = psutil.net_io_counters()
    now = time.time()
    down_kbps = up_kbps = 0.0
    if _PREV_NET["t"] is not None:
        elapsed = max(now - _PREV_NET["t"], 1e-6)
        down_kbps = round(max(0.0, (net.bytes_recv - _PREV_NET["rx"]) / 1024.0 / elapsed), 1)
        up_kbps = round(max(0.0, (net.bytes_sent - _PREV_NET["tx"]) / 1024.0 / elapsed), 1)
    _PREV_NET.update({"t": now, "rx": net.bytes_recv, "tx": net.bytes_sent})
    addrs = []
    for name, items in psutil.net_if_addrs().items():
        for a in items:
            if a.family.name in ("AF_INET", "AF_INET6"):
                addrs.append({"iface": name, "address": a.address})

    disks = []
    for p in psutil.disk_partitions(all=False):
        try:
            u = psutil.disk_usage(p.mountpoint)
        except Exception:
            continue
        disks.append(
            {
                "device": p.device,
                "mount": p.mountpoint,
                "fstype": p.fstype,
                "total": u.total,
                "used": u.used,
                "free": u.free,
                "percent": u.percent,
            }
        )

    procs: List[Dict[str, Any]] = []
    for proc in psutil.process_iter(
        ["pid", "name", "username", "cpu_percent", "memory_info", "status"]
    ):
        try:
            info = proc.info
            mem = info.get("memory_info")
            procs.append(
                {
                    "pid": info.get("pid"),
                    "name": info.get("name") or "?",
                    "user": info.get("username") or "?",
                    "cpu": info.get("cpu_percent") or 0.0,
                    "rss": mem.rss if mem else 0,
                    "status": info.get("status") or "?",
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    procs.sort(key=lambda x: x.get("rss") or 0, reverse=True)
    top = procs[:500]

    snap = {
        "ts": int(time.time()),
        "host": {
            "hostname": platform.node(),
            "os": f"{platform.system()} {platform.release()}",
            "arch": platform.machine(),
            "python": platform.python_version(),
        },
        "cpu": {
            "model": platform.processor() or "CPU",
            "cores_logical": psutil.cpu_count(logical=True),
            "cores_physical": psutil.cpu_count(logical=False),
            "percent": sum(per_cpu) / max(len(per_cpu), 1),
            "per_core": per_cpu,
            "freq_mhz": freqs.current if freqs else None,
            "temp_c": _cpu_temp(),
            "load_avg": list(os.getloadavg()) if hasattr(os, "getloadavg") else [],
        },
        "memory": {
            "total": vm.total,
            "used": vm.used,
            "available": vm.available,
            "percent": vm.percent,
            "cached": getattr(vm, "cached", 0) or 0,
            "buffers": getattr(vm, "buffers", 0) or 0,
            "swap_total": sw.total,
            "swap_used": sw.used,
            "swap_percent": sw.percent,
        },
        "disks": disks,
        "network": {
            "bytes_sent": net.bytes_sent,
            "bytes_recv": net.bytes_recv,
            "download_kbps": down_kbps,
            "upload_kbps": up_kbps,
            "packets_sent": net.packets_sent,
            "packets_recv": net.packets_recv,
            "errin": net.errin,
            "errout": net.errout,
            "dropin": net.dropin,
            "dropout": net.dropout,
            "addresses": addrs,
        },
        "uptime_seconds": int(time.time() - boot),
        "processes_top": top,
    }
    _HISTORY.append(
        {
            "t": snap["ts"],
            "mem": round(snap["memory"]["percent"], 1),
            "cpu": round(snap["cpu"]["percent"], 1),
            "download_kbps": down_kbps,
            "upload_kbps": up_kbps,
        }
    )
    snap["history"] = list(_HISTORY)
    return snap
