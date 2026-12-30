#!/usr/bin/env python3
"""Local visual UI for xdl: queue, live progress, library, playback."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Optional
import urllib.parse
from urllib.parse import parse_qs, unquote, urlparse

import baidu_sync
import xdl

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "web"
DEFAULT_OUT = ROOT / "downloads"
LIBRARY_NAME = ".xdl-library.json"
SETTINGS_NAME = ".xdl-settings.json"
THUMBS = ".thumbs"

lock = threading.RLock()
jobs: dict[str, dict[str, Any]] = {}
job_order: list[str] = []
subscribers: list[Queue] = []
bound_port: Optional[int] = None
settings = {
    "out_dir": str(DEFAULT_OUT),
    "quality": "best",
    "proxy": "system",
    "eve568_u": "",
    "eve568_n": "",
    "eve568_s": "",
    "eve568_origin": "",
    "xh_login_id": "a10006",
    "xh_password": "Aa11221122",
    "watch_hour": 9,
    "watch_enabled": True,
    "watch_last_date": "",
    "watches": [],
}
worker_busy = False
watch_busy = False
stop_worker = threading.Event()
BAIDU_ROOT = "/AI 漫剧"
baidu_queue: "Queue[str]" = Queue()
ACTIVE_JOB_STATUSES = {"queued", "resolving", "downloading", "uploading"}


def log(msg: str) -> None:
    print(msg, flush=True)


def out_dir() -> Path:
    path = Path(settings["out_dir"]).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    (path / THUMBS).mkdir(parents=True, exist_ok=True)
    return path


def library_path() -> Path:
    return out_dir() / LIBRARY_NAME


def thumbs_dir() -> Path:
    path = out_dir() / THUMBS
    path.mkdir(parents=True, exist_ok=True)
    return path


def watch_covers_dir() -> Path:
    path = thumbs_dir() / "watches"
    path.mkdir(parents=True, exist_ok=True)
    return path


def watch_cover_name(video_id: str) -> str:
    vid = re.sub(r"[^0-9A-Za-z_-]+", "", str(video_id or "").strip()) or "unknown"
    return f"watch-{vid}.jpg"


def watch_cover_path(video_id: str) -> Path:
    return watch_covers_dir() / watch_cover_name(video_id)


def cache_watch_cover(video_id: str, url: str, force: bool = False) -> str:
    vid = str(video_id or "").strip()
    src = (url or "").strip()
    if not vid or not src:
        return ""
    dest = watch_cover_path(vid)
    if dest.exists() and dest.stat().st_size > 0 and not force:
        return f"/thumb/watches/{dest.name}"
    try:
        image = xdl.fetch_huangguo_image(src, timeout=20)
    except Exception:
        return f"/thumb/watches/{dest.name}" if dest.exists() and dest.stat().st_size > 0 else ""
    tmp = dest.with_suffix(".tmp")
    tmp.write_bytes(image)
    tmp.replace(dest)
    return f"/thumb/watches/{dest.name}"


def public_watch_item(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    vid = str(item.get("video_id") or "")
    cached = watch_cover_path(vid)
    if cached.exists() and cached.stat().st_size > 0:
        out["cover"] = f"/thumb/watches/{cached.name}"
    else:
        out["cover"] = ""
    return out


def settings_path() -> Path:
    return ROOT / SETTINGS_NAME


def public_settings() -> dict[str, Any]:
    proxy = xdl.proxy_status()
    return {
        "out_dir": settings["out_dir"],
        "quality": settings["quality"],
        "proxy": settings["proxy"],
        "proxy_mode": proxy["mode"],
        "proxy_env": proxy["env"],
        "proxy_label": proxy["label"],
        "eve568_u": settings.get("eve568_u") or "",
        "eve568_n": settings.get("eve568_n") or "",
        "eve568_s": settings.get("eve568_s") or "",
        "eve568_origin": settings.get("eve568_origin") or "",
        "xh_login_id": settings.get("xh_login_id") or "",
        "watch_hour": int(settings.get("watch_hour") or 9),
        "watch_enabled": bool(settings.get("watch_enabled", True)),
        "watch_last_date": settings.get("watch_last_date") or "",
        "watch_busy": watch_busy,
        "service": service_status(),
    }


def persist_settings() -> None:
    payload = {
        "out_dir": settings["out_dir"],
        "quality": settings["quality"],
        "proxy": settings["proxy"],
        "eve568_u": settings.get("eve568_u") or "",
        "eve568_n": settings.get("eve568_n") or "",
        "eve568_s": settings.get("eve568_s") or "",
        "eve568_origin": settings.get("eve568_origin") or "",
        "xh_login_id": settings.get("xh_login_id") or "",
        "xh_password": settings.get("xh_password") or "",
        "watch_hour": int(settings.get("watch_hour") or 9),
        "watch_enabled": bool(settings.get("watch_enabled", True)),
        "watch_last_date": settings.get("watch_last_date") or "",
        "watches": list(settings.get("watches") or []),
    }
    settings_path().write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _sanitize_watches(raw: Any) -> list[dict[str, Any]]:
    items = raw if isinstance(raw, list) else []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url or not xdl.is_huangguo_video_url(url):
            continue
        url = xdl.huangguo_series_url(url)
        if url in seen:
            continue
        seen.add(url)
        _host, video_id, _ep = xdl.huangguo_video_parts(url)
        try:
            listed = int(item.get("listed") or 0)
        except (TypeError, ValueError):
            listed = 0
        try:
            total = int(item.get("total") or 0)
        except (TypeError, ValueError):
            total = 0
        try:
            local = int(item.get("local") or 0)
        except (TypeError, ValueError):
            local = 0
        out.append(
            {
                "url": url,
                "video_id": str(item.get("video_id") or video_id),
                "title": str(item.get("title") or f"黄果短剧-{video_id}"),
                "thumbnail": str(item.get("thumbnail") or ""),
                "badge": str(item.get("badge") or ""),
                "complete": bool(item.get("complete")),
                "listed": max(0, listed),
                "total": max(0, total),
                "local": max(0, local),
                "cloud": 0,
                "baidu": True,
                "quality": str(item.get("quality") or settings.get("quality") or "best"),
                "enabled": bool(item.get("enabled", True)),
                "error": str(item.get("error") or ""),
                "last_check": 0.0,
                "last_new": 0,
            }
        )
        try:
            out[-1]["last_check"] = float(item.get("last_check") or 0)
        except (TypeError, ValueError):
            out[-1]["last_check"] = 0.0
        try:
            out[-1]["last_new"] = int(item.get("last_new") or 0)
        except (TypeError, ValueError):
            out[-1]["last_new"] = 0
        try:
            out[-1]["cloud"] = max(0, int(item.get("cloud") or 0))
        except (TypeError, ValueError):
            out[-1]["cloud"] = 0
        out[-1]["baidu"] = True
        out[-1]["folder"] = str(item.get("folder") or "")
        out[-1]["cloud_status"] = str(item.get("cloud_status") or "")
    return out


def public_watches() -> list[dict[str, Any]]:
    with lock:
        return [public_watch_item(item) for item in settings.get("watches") or []]


def emit_watches() -> None:
    publish({"type": "watches", "watches": public_watches(), "settings": public_settings()})


def warmup_watch_covers() -> None:
    with lock:
        items = [dict(item) for item in settings.get("watches") or []]
    changed = False
    for item in items:
        vid = str(item.get("video_id") or "")
        url = str(item.get("thumbnail") or "")
        if not vid or not url:
            continue
        dest = watch_cover_path(vid)
        if dest.exists() and dest.stat().st_size > 0:
            continue
        if cache_watch_cover(vid, url):
            changed = True
    if changed:
        emit_watches()


def _find_watch(url: str) -> Optional[dict[str, Any]]:
    url = xdl.huangguo_series_url(url) if xdl.is_huangguo_video_url(url) else (url or "").strip()
    for item in settings.get("watches") or []:
        if item.get("url") == url:
            return item
    return None


def add_watches(
    urls: list[str],
    quality: str = "",
    baidu: bool = False,
    refresh: bool = True,
    enable_existing: bool = True,
) -> list[dict[str, Any]]:
    created: list[dict[str, Any]] = []
    with lock:
        watches = list(settings.get("watches") or [])
        settings["watches"] = watches
        known = {item.get("url") for item in watches}
        for raw in urls:
            text = (raw or "").strip()
            if not text or not xdl.is_huangguo_video_url(text):
                continue
            url = xdl.huangguo_series_url(text)
            if url in known:
                for item in watches:
                    if item.get("url") == url:
                        if enable_existing:
                            item["enabled"] = True
                        if quality:
                            item["quality"] = quality
                        item["baidu"] = bool(baidu) or bool(item.get("baidu"))
                        created.append(dict(item))
                continue
            _host, video_id, _ep = xdl.huangguo_video_parts(url)
            item = {
                "url": url,
                "video_id": video_id,
                "title": f"黄果短剧-{video_id}",
                "thumbnail": "",
                "badge": "",
                "complete": False,
                "listed": 0,
                "total": 0,
                "local": 0,
                "cloud": 0,
                "baidu": bool(baidu),
                "quality": quality or settings.get("quality") or "best",
                "enabled": True,
                "error": "",
                "last_check": 0,
                "last_new": 0,
                "folder": "",
                "cloud_status": "",
            }
            watches.append(item)
            known.add(url)
            created.append(dict(item))
        persist_settings()
    emit_watches()
    if created and refresh:
        refresh_urls = [item["url"] for item in created]
        threading.Thread(target=lambda: check_watches(urls=refresh_urls), name="xdl-watch-refresh", daemon=True).start()
    return created


def import_watches_from_cloud(
    tree: dict[str, set[str]],
    index: Optional[dict[str, Any]] = None,
) -> int:
    """Add Huangguo series found on Netdisk. Complete series stay off the daily scan."""
    series = baidu_sync.series_from_cloud_tree(tree)
    done_ids = baidu_sync.complete_ids(index or {})
    if not series:
        return 0
    added = 0
    quality = str(settings.get("quality") or "best")
    with lock:
        watches = list(settings.get("watches") or [])
        settings["watches"] = watches
        by_url = {item.get("url"): item for item in watches}
        by_id = {str(item.get("video_id") or ""): item for item in watches if item.get("video_id")}
        for rec in series:
            vid = str(rec.get("video_id") or "").strip()
            if not vid:
                continue
            url = xdl.huangguo_series_url(f"https://huangguoai.com/video/{vid}/")
            title = str(rec.get("title") or f"黄果短剧-{vid}")
            cloud = int(rec.get("cloud") or 0)
            folder = str(rec.get("folder") or "")
            done = vid in done_ids
            stored = by_url.get(url) or by_id.get(vid)
            if stored:
                stored["cloud"] = cloud
                stored["baidu"] = True
                if folder:
                    stored["folder"] = folder
                if done:
                    stored["complete"] = True
                    stored["enabled"] = False
                    stored["cloud_status"] = "complete"
                if title and (not stored.get("title") or str(stored.get("title")).startswith("黄果短剧-")):
                    stored["title"] = title
                continue
            item = {
                "url": url,
                "video_id": vid,
                "title": title,
                "thumbnail": "",
                "badge": "",
                "complete": done,
                "listed": 0,
                "total": 0,
                "local": 0,
                "cloud": cloud,
                "baidu": True,
                "quality": quality,
                "enabled": not done,
                "error": "",
                "last_check": 0,
                "last_new": 0,
                "folder": folder,
                "cloud_status": "complete" if done else "updating",
            }
            watches.append(item)
            by_url[url] = item
            by_id[vid] = item
            added += 1
        persist_settings()
    if added:
        log(f"网盘发现 {len(series)} 部，新纳入追剧 {added} 部")
        emit_watches()
    return added


def apply_complete_index(index: dict[str, Any]) -> None:
    """Mark locally stored watches that the cloud index already lists as complete."""
    done = baidu_sync.complete_ids(index)
    if not done:
        return
    changed = False
    with lock:
        for item in settings.get("watches") or []:
            vid = str(item.get("video_id") or "")
            rec = (index.get("series") or {}).get(vid) or {}
            if vid and vid in done:
                if item.get("enabled") or item.get("cloud_status") != "complete":
                    item["enabled"] = False
                    item["complete"] = True
                    item["cloud_status"] = "complete"
                    if rec.get("folder"):
                        item["folder"] = rec.get("folder")
                    if rec.get("badge"):
                        item["badge"] = rec.get("badge")
                    if rec.get("cloud"):
                        item["cloud"] = rec.get("cloud")
                    changed = True
        if changed:
            persist_settings()
    if changed:
        emit_watches()


def record_watch_index(
    index: dict[str, Any],
    item: dict[str, Any],
    finished: bool,
    tree: Optional[dict[str, set[str]]] = None,
) -> None:
    vid = str(item.get("video_id") or "").strip()
    if not vid:
        return
    folder = str(item.get("folder") or "")
    if not folder and tree:
        for rec in baidu_sync.series_from_cloud_tree(tree):
            if str(rec.get("video_id")) == vid and rec.get("folder"):
                folder = str(rec["folder"])
                break
    rec = {
        "video_id": vid,
        "title": str(item.get("title") or ""),
        "folder": folder,
        "status": "complete" if finished else "updating",
        "cloud": int(item.get("cloud") or 0),
        "total": int(item.get("total") or 0),
        "listed": int(item.get("listed") or 0),
        "badge": str(item.get("badge") or ""),
        "checked": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    series = index.setdefault("series", {})
    prev = series.get(vid) or {}
    if prev.get("folder") and not rec["folder"]:
        rec["folder"] = prev["folder"]
    series[vid] = rec
    with lock:
        stored = _find_watch(item.get("url") or "")
        if stored:
            stored["folder"] = rec["folder"]
            stored["cloud_status"] = rec["status"]
            persist_settings()
    if not rec["folder"]:
        return
    marker = f"{BAIDU_ROOT.rstrip('/')}/{rec['folder']}/{baidu_sync.DONE_MARK}"
    if finished:
        try:
            baidu_sync.write_done_marker(BAIDU_ROOT, rec["folder"], rec)
        except Exception as err:  # noqa: BLE001
            log(f"写完结标记失败 {rec.get('title') or vid}: {err}")
    else:
        try:
            baidu_sync.remove_remote(marker)
        except Exception as err:  # noqa: BLE001
            log(f"去掉完结标记失败 {rec.get('title') or vid}: {err}")


def update_watch(url: str, **fields: Any) -> dict[str, Any]:
    with lock:
        item = _find_watch(url)
        if not item:
            raise ValueError("追剧列表里没有这部剧")
        if "enabled" in fields:
            item["enabled"] = bool(fields["enabled"])
        if "baidu" in fields:
            item["baidu"] = bool(fields["baidu"])
        if fields.get("quality"):
            item["quality"] = str(fields["quality"])
        persist_settings()
        snap = dict(item)
    emit_watches()
    return snap


def remove_watch(url: str) -> bool:
    with lock:
        before = list(settings.get("watches") or [])
        url = xdl.huangguo_series_url(url) if xdl.is_huangguo_video_url(url) else (url or "").strip()
        settings["watches"] = [item for item in before if item.get("url") != url]
        changed = len(settings["watches"]) != len(before)
        if changed:
            persist_settings()
    if changed:
        emit_watches()
    return changed


def _pending_huangguo_sources() -> set[str]:
    pending: set[str] = set()
    with lock:
        for job in jobs.values():
            if job.get("status") in ACTIVE_JOB_STATUSES and xdl.is_huangguo_video_url(job.get("source") or ""):
                pending.add(xdl.normalize_huangguo_video_url(job.get("source") or ""))
    return pending


def _enqueue_missing_huangguo(
    progress: dict[str, Any],
    quality: str,
    baidu: bool,
    have: Optional[set[int]] = None,
) -> int:
    """Queue listed episodes that are not already kept (cloud or local) or in the job queue."""
    video_id = progress["video_id"]
    folder = xdl.safe_filename(progress.get("title") or f"黄果短剧-{video_id}")
    kept = set(have) if have is not None else set(xdl.local_huangguo_episode_ids(out_dir(), video_id))
    pending = _pending_huangguo_sources()
    created = 0
    for ep in progress.get("episode_ids") or []:
        if ep in kept:
            continue
        ep_url = f"https://{progress['host']}/video/{video_id}/" if ep <= 1 else f"https://{progress['host']}/video/{video_id}/ep-{ep}/"
        if xdl.normalize_huangguo_video_url(ep_url) in pending:
            continue
        new_job(ep_url, quality, subdir=folder, baidu=baidu)
        pending.add(xdl.normalize_huangguo_video_url(ep_url))
        created += 1
    return created


def check_one_watch(
    item: dict[str, Any],
    cloud_tree: Optional[dict[str, set[str]]] = None,
    index: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    progress = xdl.huangguo_video_progress(item["url"])
    local_ids = xdl.local_huangguo_episode_ids(out_dir(), progress["video_id"])
    quality = item.get("quality") or settings.get("quality") or "best"
    use_cloud = bool(item.get("baidu"))
    cloud_ids: list[int] = []
    cloud_err = ""
    tree: Optional[dict[str, set[str]]] = cloud_tree
    if use_cloud:
        try:
            tree = cloud_tree if cloud_tree is not None else baidu_sync.remote_tree(BAIDU_ROOT)
            cloud_ids = baidu_sync.episode_ids_from_tree(tree, progress["video_id"])
            if not cloud_ids:
                folder = str(item.get("folder") or "")
                if tree is not None and folder and folder not in tree:
                    tree[folder] = baidu_sync.remote_folder_files(BAIDU_ROOT, folder)
                    cloud_ids = baidu_sync.episode_ids_from_tree(tree, progress["video_id"])
        except Exception as err:  # noqa: BLE001
            cloud_err = str(err)
            log(f"追剧读网盘失败 {progress.get('title') or item.get('url')}: {err}")
    kept = set(cloud_ids) if use_cloud and not cloud_err else set(local_ids)
    new_count = _enqueue_missing_huangguo(progress, quality, use_cloud, have=kept)
    listed = int(progress.get("listed") or 0)
    owned = len(cloud_ids) if use_cloud and not cloud_err else len(local_ids)
    finished = bool(progress.get("complete")) and new_count == 0 and owned >= listed
    with lock:
        stored = _find_watch(item["url"])
        if stored:
            stored.update(
                {
                    "title": progress.get("title") or stored.get("title") or "",
                    "thumbnail": progress.get("thumbnail") or stored.get("thumbnail") or "",
                    "badge": progress.get("badge") or stored.get("badge") or "",
                    "complete": bool(progress.get("complete")),
                    "listed": listed,
                    "total": int(progress.get("total") or 0),
                    "local": len(local_ids),
                    "cloud": len(cloud_ids),
                    "video_id": progress.get("video_id") or stored.get("video_id"),
                    "error": cloud_err,
                    "last_check": time.time(),
                    "last_new": new_count,
                }
            )
            if finished:
                stored["enabled"] = False
                stored["cloud_status"] = "complete"
            else:
                stored["enabled"] = True
                stored["cloud_status"] = "updating" if use_cloud else ""
            persist_settings()
            snap = dict(stored)
        else:
            snap = dict(item)
            snap["last_new"] = new_count
            snap["cloud"] = len(cloud_ids)
    thumb_url = str(snap.get("thumbnail") or "")
    video_id = str(snap.get("video_id") or "")
    if thumb_url and video_id:
        cache_watch_cover(video_id, thumb_url)
    if index is not None:
        record_watch_index(index, snap, finished, tree=tree)
    emit_watches()
    where = f"网盘 {len(cloud_ids)}" if use_cloud and not cloud_err else f"本地 {len(local_ids)}"
    if cloud_err:
        log(f"追剧网盘不可用，按本地跳过 {progress.get('title')}：{cloud_err}")
    if finished:
        log(f"追剧完结 {progress.get('title')} {progress.get('badge') or '全' + str(listed) + '集'}，{where}")
    elif new_count:
        log(f"追剧补下 {progress.get('title')} 新 {new_count} 集（{where}）")
    else:
        log(f"追剧无新集 {progress.get('title')} {where} / 线上 {listed}")
    return snap


def check_watches(
    urls: Optional[list[str]] = None,
    mark_daily: bool = False,
    recheck_complete: bool = False,
) -> dict[str, Any]:
    global watch_busy
    wanted = {xdl.huangguo_series_url(u) for u in (urls or []) if xdl.is_huangguo_video_url(u)}
    full = not wanted
    with lock:
        if watch_busy:
            return {"ok": True, "busy": True, "watches": public_watches()}
        watch_busy = True
    checked = 0
    queued = 0
    errors = 0
    imported = 0
    skipped = 0
    scanned = 0
    cloud_err = ""
    cloud_tree: Optional[dict[str, set[str]]] = None
    index: dict[str, Any] = baidu_sync.empty_watch_index()
    index_dirty = False
    try:
        try:
            index = baidu_sync.load_watch_index(BAIDU_ROOT)
        except Exception as err:  # noqa: BLE001
            log(f"读追剧汇总失败，当没有汇总: {err}")
            index = baidu_sync.empty_watch_index()
        apply_complete_index(index)
        if full:
            try:
                dir_names = baidu_sync.remote_dir_names(BAIDU_ROOT)
            except Exception as err:  # noqa: BLE001
                cloud_err = str(err)
                log(f"追剧拉取网盘目录失败: {err}")
                if mark_daily:
                    today = time.strftime("%Y-%m-%d")
                    with lock:
                        settings["watch_last_date"] = today
                        persist_settings()
                raise RuntimeError(cloud_err or "读不到百度网盘目录")
            with lock:
                extra = {
                    str(item.get("folder") or "")
                    for item in settings.get("watches") or []
                    if item.get("enabled") and item.get("folder")
                }
            scan_names = (
                [name for name in dir_names if name]
                if recheck_complete
                else baidu_sync.folders_to_scan(dir_names, index, extra)
            )
            skipped = max(0, len(dir_names) - len(scan_names))
            cloud_tree = {}
            for folder in scan_names:
                if stop_worker.is_set():
                    break
                try:
                    cloud_tree[folder] = baidu_sync.remote_folder_files(BAIDU_ROOT, folder)
                    scanned += 1
                except Exception as err:  # noqa: BLE001
                    errors += 1
                    log(f"追剧列目录失败 {folder}: {err}")
            imported = import_watches_from_cloud(cloud_tree, index=index)
            log(f"追剧扫网盘 {scanned} 部，跳过已完结 {skipped} 部")
        else:
            try:
                cloud_tree = baidu_sync.remote_tree(BAIDU_ROOT)
            except Exception as err:  # noqa: BLE001
                log(f"追剧拉取网盘目录失败: {err}")
                cloud_tree = None
        with lock:
            items = [dict(item) for item in settings.get("watches") or []]
            if wanted:
                items = [item for item in items if item.get("url") in wanted]
            elif not recheck_complete:
                items = [item for item in items if item.get("enabled")]
        for item in items:
            if stop_worker.is_set():
                break
            try:
                snap = check_one_watch(item, cloud_tree=cloud_tree, index=index)
                checked += 1
                queued += int(snap.get("last_new") or 0)
                index_dirty = True
            except Exception as err:  # noqa: BLE001
                errors += 1
                log(f"追剧检测失败 {item.get('title') or item.get('url')}: {err}")
                with lock:
                    stored = _find_watch(item.get("url") or "")
                    if stored:
                        stored["error"] = str(err)
                        stored["last_check"] = time.time()
                        persist_settings()
                emit_watches()
        if index_dirty or imported:
            try:
                baidu_sync.save_watch_index(BAIDU_ROOT, index)
            except Exception as err:  # noqa: BLE001
                log(f"写追剧汇总失败: {err}")
        if mark_daily:
            today = time.strftime("%Y-%m-%d")
            with lock:
                settings["watch_last_date"] = today
                persist_settings()
        complete_n = len(baidu_sync.complete_ids(index))
        updating_n = max(0, len(index.get("series") or {}) - complete_n)
        return {
            "ok": True,
            "busy": False,
            "checked": checked,
            "queued": queued,
            "errors": errors,
            "imported": imported,
            "skipped": skipped,
            "scanned": scanned,
            "complete": complete_n,
            "updating": updating_n,
            "cloud": len(baidu_sync.series_from_cloud_tree(cloud_tree)) if cloud_tree is not None else 0,
            "watches": public_watches(),
            "settings": public_settings(),
        }
    finally:
        watch_busy = False
        emit_watches()


def watch_loop() -> None:
    time.sleep(8)
    while not stop_worker.is_set():
        hour = int(settings.get("watch_hour") or 9)
        today = time.strftime("%Y-%m-%d")
        now = time.localtime()
        due = (
            bool(settings.get("watch_enabled", True))
            and now.tm_hour >= hour
            and settings.get("watch_last_date") != today
        )
        if due:
            log(f"追剧定时检测 {today} {hour:02d}:00")
            try:
                check_watches(mark_daily=True)
            except Exception as err:  # noqa: BLE001
                log(f"追剧定时失败: {err}")
        stop_worker.wait(60)


LAUNCH_LABEL = "com.oppositenum.xdl"
LAUNCH_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_LABEL}.plist"
SERVICE_LOG = ROOT / ".xdl-serve.log"


def launchctl_bin() -> str:
    for cand in ("/bin/launchctl", "/usr/bin/launchctl"):
        if Path(cand).exists():
            return cand
    found = shutil.which("launchctl")
    return found or "launchctl"


def service_status() -> dict[str, Any]:
    installed = LAUNCH_PLIST.exists()
    running = False
    if sys.platform == "darwin" and installed:
        proc = subprocess.run(
            [launchctl_bin(), "list", LAUNCH_LABEL],
            capture_output=True,
            text=True,
        )
        running = proc.returncode == 0
    return {
        "installed": installed,
        "running": running,
        "label": LAUNCH_LABEL,
        "plist": str(LAUNCH_PLIST),
        "log": str(SERVICE_LOG),
    }


def _xml(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def launch_path() -> str:
    xdl.ensure_tool_path()
    extras = [
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        "/usr/local/bin",
        "/usr/local/sbin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    seen: list[str] = []
    for part in extras + [p for p in (os.environ.get("PATH") or "").split(":") if p]:
        if part and part not in seen:
            seen.append(part)
    return ":".join(seen)


def write_launch_plist(port: int) -> None:
    python = sys.executable
    script = str((ROOT / "xdl.py").resolve())
    log_path = str(SERVICE_LOG)
    path_value = launch_path()
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{LAUNCH_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{_xml(python)}</string>
    <string>{_xml(script)}</string>
    <string>--serve</string>
    <string>--daemon</string>
    <string>--port</string>
    <string>{int(port)}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>{_xml(str(ROOT))}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>{_xml(path_value)}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>{_xml(log_path)}</string>
  <key>StandardErrorPath</key>
  <string>{_xml(log_path)}</string>
</dict>
</plist>
"""
    LAUNCH_PLIST.parent.mkdir(parents=True, exist_ok=True)
    LAUNCH_PLIST.write_text(plist, encoding="utf-8")


def load_background_service() -> dict[str, Any]:
    if not LAUNCH_PLIST.exists():
        return service_status()
    subprocess.run([launchctl_bin(), "unload", str(LAUNCH_PLIST)], capture_output=True, text=True)
    proc = subprocess.run([launchctl_bin(), "load", str(LAUNCH_PLIST)], capture_output=True, text=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(detail or "launchctl load 失败")
    return service_status()


def install_background_service(port: int) -> dict[str, Any]:
    if sys.platform != "darwin":
        raise RuntimeError("后台常驻目前只支持 macOS LaunchAgent")
    write_launch_plist(port)
    occupying = bound_port is not None and int(port) == int(bound_port)
    if occupying:
        log(f"已登记后台服务 {LAUNCH_LABEL}，关掉当前窗口后由系统接管")
        status = service_status()
        status["deferred"] = True
        return status
    status = load_background_service()
    log(f"已安装后台服务 {LAUNCH_LABEL}，关浏览器也会继续追剧")
    return status


def uninstall_background_service() -> dict[str, Any]:
    if LAUNCH_PLIST.exists():
        subprocess.run([launchctl_bin(), "unload", str(LAUNCH_PLIST)], capture_output=True, text=True)
        LAUNCH_PLIST.unlink(missing_ok=True)
        log("已卸载后台服务")
    return service_status()


def _persist_eve568_creds(creds: dict) -> None:
    if creds.get("u"):
        settings["eve568_u"] = str(creds.get("u") or "")
        settings["eve568_n"] = str(creds.get("n") or "")
        settings["eve568_s"] = str(creds.get("s") or "")
        if creds.get("origin"):
            settings["eve568_origin"] = str(creds.get("origin") or "")
        persist_settings()


def apply_proxy(value: str) -> dict[str, Any]:
    status = xdl.set_proxy(value)
    settings["proxy"] = "direct" if status["mode"] == "direct" else (status["url"] if status["mode"] == "explicit" else "system")
    persist_settings()
    return public_settings()


def load_persisted_settings(cli_out: Optional[str] = None, cli_proxy: Optional[str] = None) -> None:
    path = settings_path()
    saved: dict[str, Any] = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                saved = data
        except (OSError, json.JSONDecodeError):
            saved = {}
    if saved.get("quality"):
        settings["quality"] = str(saved["quality"])
    try:
        hour = int(saved.get("watch_hour") if saved.get("watch_hour") is not None else 9)
        settings["watch_hour"] = min(23, max(0, hour))
    except (TypeError, ValueError):
        settings["watch_hour"] = 9
    if "watch_enabled" in saved:
        settings["watch_enabled"] = bool(saved.get("watch_enabled"))
    settings["watch_last_date"] = str(saved.get("watch_last_date") or "")
    settings["watches"] = _sanitize_watches(saved.get("watches"))
    for key in ("eve568_u", "eve568_n", "eve568_s", "eve568_origin", "xh_login_id", "xh_password"):
        if saved.get(key):
            settings[key] = str(saved[key])
    xdl.set_eve568_account(
        login_id=settings.get("xh_login_id") or "",
        password=settings.get("xh_password") or "",
    )
    xdl.set_eve568_cred_listener(_persist_eve568_creds)
    if settings.get("eve568_u") and settings.get("eve568_n") and settings.get("eve568_s"):
        xdl.set_eve568_creds(
            {
                "u": settings.get("eve568_u") or "",
                "n": settings.get("eve568_n") or "",
                "s": settings.get("eve568_s") or "",
                "origin": settings.get("eve568_origin") or "",
            }
        )
    if cli_out:
        settings["out_dir"] = str(Path(cli_out).expanduser())
    elif saved.get("out_dir"):
        settings["out_dir"] = str(Path(saved["out_dir"]).expanduser())
    proxy_value = cli_proxy if cli_proxy and cli_proxy != "system" else saved.get("proxy") or cli_proxy or "system"
    try:
        apply_proxy(str(proxy_value))
    except (ValueError, RuntimeError) as err:
        log(f"代理设置无效，改回系统环境: {err}")
        apply_proxy("system")


def load_library() -> list[dict[str, Any]]:
    path = library_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def save_library(items: list[dict[str, Any]]) -> None:
    library_path().write_text(
        json.dumps(items, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def upsert_library(item: dict[str, Any]) -> dict[str, Any]:
    items = load_library()
    key = item.get("filename") or item.get("id")
    items = [x for x in items if (x.get("filename") or x.get("id")) != key]
    items.insert(0, item)
    save_library(items)
    return item


def remove_library(filename: str) -> None:
    items = [x for x in load_library() if x.get("filename") != filename]
    save_library(items)


def guess_from_filename(path: Path) -> dict[str, Any]:
    stem = path.stem
    author = ""
    tweet_id = ""
    quality = ""
    parts = stem.split("-")
    if len(parts) >= 3 and parts[-1].endswith("p") and parts[-1][:-1].isdigit():
        quality = parts[-1]
        tweet_id = parts[-2] if parts[-2].isdigit() else ""
        author = "-".join(parts[:-2]) if tweet_id else parts[0]
    elif len(parts) >= 2 and parts[-1].isdigit():
        tweet_id = parts[-1]
        author = "-".join(parts[:-1])
    stat = path.stat()
    return {
        "id": stem,
        "filename": path.name,
        "author": author or "unknown",
        "tweet_id": tweet_id,
        "text": "",
        "duration": 0,
        "quality": quality or "video",
        "width": 0,
        "height": int(quality[:-1]) if quality.endswith("p") and quality[:-1].isdigit() else 0,
        "bitrate": 0,
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "url": f"https://x.com/{author}/status/{tweet_id}" if author and tweet_id else "",
        "thumb": f"/thumb/{stem}.jpg" if (thumbs_dir() / f"{stem}.jpg").exists() else "",
    }


def scan_library() -> list[dict[str, Any]]:
    folder = out_dir()
    saved = {item.get("filename"): item for item in load_library() if item.get("filename")}
    found: list[dict[str, Any]] = []
    seen = set()
    videos: list[Path] = []
    for pattern in ("*.mp4", "*.jpg", "*.jpeg", "*.png", "*.webp", "*.gif"):
        videos.extend(folder.glob(pattern))
        videos.extend(folder.glob(f"*/*{pattern[1:]}"))
    for path in sorted(videos, key=lambda p: p.stat().st_mtime, reverse=True):
        if path.name.startswith("."):
            continue
        rel = library_relpath(path)
        if rel in seen:
            continue
        seen.add(rel)
        item = dict(saved.get(rel) or saved.get(path.name) or guess_from_filename(path))
        stat = path.stat()
        item["filename"] = rel
        item["id"] = path.stem
        item["size"] = stat.st_size
        item["mtime"] = stat.st_mtime
        thumb = thumbs_dir() / f"{path.stem}.jpg"
        if thumb.exists():
            item["thumb"] = f"/thumb/{path.stem}.jpg"
        else:
            item["thumb"] = extract_thumb(path) or item.get("thumb") or ""
        found.append(item)
    save_library(found)
    return found


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    data = dict(job)
    data.pop("cancel", None)
    return data


def snapshot() -> dict[str, Any]:
    with lock:
        job_list = [public_job(jobs[i]) for i in job_order if i in jobs]
    return {
        "settings": public_settings(),
        "jobs": job_list,
        "library": scan_library(),
        "watches": public_watches(),
    }


def publish(event: dict[str, Any]) -> None:
    payload = json.dumps(event, ensure_ascii=False)
    dead = []
    with lock:
        targets = list(subscribers)
    for q in targets:
        try:
            q.put_nowait(payload)
        except Exception:
            dead.append(q)
    if dead:
        with lock:
            for q in dead:
                if q in subscribers:
                    subscribers.remove(q)


def emit_job(job: dict[str, Any]) -> None:
    publish({"type": "job", "job": public_job(job)})


def library_relpath(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(out_dir().resolve())).replace("\\", "/")
    except ValueError:
        return path.name


def media_path(rel: str) -> Optional[Path]:
    rel = (rel or "").replace("\\", "/").lstrip("/")
    if not rel or ".." in Path(rel).parts:
        return None
    path = (out_dir() / rel).resolve()
    try:
        path.relative_to(out_dir().resolve())
    except ValueError:
        return None
    return path


def new_job(source: str, quality: str, subdir: str = "", baidu: bool = False) -> dict[str, Any]:
    job = {
        "id": uuid.uuid4().hex[:12],
        "source": source,
        "quality": quality,
        "subdir": subdir,
        "baidu": bool(baidu),
        "baidu_dest": "",
        "status": "queued",
        "stage": "等待中",
        "author": "",
        "tweet_id": "",
        "text": "",
        "filename": "",
        "thumb": "",
        "percent": 0,
        "downloaded": 0,
        "total": 0,
        "speed": 0,
        "eta": 0,
        "error": "",
        "created": time.time(),
        "updated": time.time(),
        "cancel": False,
    }
    with lock:
        jobs[job["id"]] = job
        job_order.insert(0, job["id"])
    emit_job(job)
    return job


def retry_failed_jobs(job_ids: Optional[list[str]] = None) -> list[dict[str, Any]]:
    with lock:
        candidates = []
        if job_ids:
            wanted = {str(item) for item in job_ids if item}
            for job_id in job_order:
                job = jobs.get(job_id)
                if job and job_id in wanted and job.get("status") == "error":
                    candidates.append(dict(job))
        else:
            for job_id in job_order:
                job = jobs.get(job_id)
                if job and job.get("status") == "error":
                    candidates.append(dict(job))
    created: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for job in candidates:
        source = (job.get("source") or "").strip()
        if not source:
            continue
        quality = (job.get("quality") or settings.get("quality") or "best").strip()
        if quality in {"HLS", "video"} or quality.endswith("p"):
            quality = settings.get("quality") or "best"
        subdir = (job.get("subdir") or "").strip()
        key = (source, subdir)
        if key in seen:
            continue
        seen.add(key)
        created.append(new_job(source, quality, subdir=subdir, baidu=bool(job.get("baidu"))))
    return created


def update_job(job_id: str, **fields: Any) -> dict[str, Any]:
    with lock:
        job = jobs.get(job_id)
        if not job:
            return {}
        job.update(fields)
        job["updated"] = time.time()
        snapshot_job = dict(job)
    emit_job(snapshot_job)
    return snapshot_job


def job_cancelled(job_id: str) -> bool:
    with lock:
        job = jobs.get(job_id)
        return bool(job and job.get("cancel"))


def probe_media(video_path: Path) -> dict[str, Any]:
    ffprobe = xdl.find_tool("ffprobe")
    if not ffprobe or not video_path.exists():
        return {}
    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height:format=duration",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {}
    stream = (data.get("streams") or [{}])[0]
    duration = 0.0
    try:
        duration = float((data.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    return {
        "width": int(stream.get("width") or 0),
        "height": int(stream.get("height") or 0),
        "duration": duration,
    }


def extract_thumb(video_path: Path) -> str:
    dest = thumbs_dir() / f"{video_path.stem}.jpg"
    if dest.exists() and dest.stat().st_size > 0:
        return f"/thumb/{video_path.stem}.jpg"
    ffmpeg = xdl.find_tool("ffmpeg")
    if not ffmpeg or not video_path.exists():
        return ""
    tmp = dest.with_suffix(".tmp.jpg")
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-ss",
            "1",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-vf",
            "scale=480:-2",
            str(tmp),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if proc.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
        tmp.replace(dest)
        return f"/thumb/{video_path.stem}.jpg"
    if tmp.exists():
        tmp.unlink()
    return ""


def ensure_thumb(prepared: xdl.PreparedDownload) -> str:
    dest = thumbs_dir() / f"{prepared.dest.stem}.jpg"
    if dest.exists() and dest.stat().st_size > 0:
        return f"/thumb/{prepared.dest.stem}.jpg"
    if prepared.thumbnail and xdl.save_url_to_file(prepared.thumbnail, dest):
        return f"/thumb/{prepared.dest.stem}.jpg"
    return extract_thumb(prepared.dest)


def finish_item(job_id: str, prepared: xdl.PreparedDownload, skipped: bool, final: bool = True) -> None:
    size = prepared.dest.stat().st_size if prepared.dest.exists() else 0
    probed = probe_media(prepared.dest) if prepared.dest.exists() else {}
    if probed.get("height") and not prepared.fmt.height:
        prepared.fmt.height = int(probed["height"])
        prepared.fmt.width = int(probed.get("width") or prepared.fmt.width or 0)
    if probed.get("duration") and not prepared.duration:
        prepared.duration = float(probed["duration"])
    thumb = ensure_thumb(prepared)
    meta = prepared.to_meta(size)
    meta["filename"] = library_relpath(prepared.dest)
    meta["mtime"] = prepared.dest.stat().st_mtime if prepared.dest.exists() else time.time()
    meta["thumb"] = thumb
    upsert_library(meta)
    fields = {
        "author": prepared.author,
        "tweet_id": prepared.tweet_id,
        "text": prepared.text,
        "filename": library_relpath(prepared.dest),
        "thumb": thumb,
        "duration": prepared.duration,
        "quality": meta["quality"],
        "percent": 100,
        "downloaded": size,
        "total": size,
        "speed": 0,
        "eta": 0,
    }
    if final:
        fields["status"] = "skipped" if skipped else "done"
        fields["stage"] = "已跳过" if skipped else "已完成"
    update_job(job_id, **fields)
    publish({"type": "library"})


def run_one(job: dict[str, Any]) -> None:
    job_id = job["id"]
    source = job["source"]
    quality = job["quality"]
    folder = out_dir()
    subdir = (job.get("subdir") or "").strip()
    if subdir:
        folder = folder / Path(subdir).name
        folder.mkdir(parents=True, exist_ok=True)
    update_job(job_id, status="resolving", stage="解析中", percent=0)
    try:
        if source.startswith("http") and xdl.is_eve568_play_url(source):
            prepared_list = xdl.prepare_eve568_downloads(source, folder, skip_existing=True)
        elif source.startswith("http") and xdl.is_huangguo_video_url(source):
            prepared_list = xdl.prepare_huangguo_episode_downloads(source, folder, skip_existing=True)
        elif source.startswith("http") and xdl.is_archives_url(source):
            prepared_list = xdl.prepare_archive_downloads(source, folder, skip_existing=True)
        elif source.startswith("http") and "video.twimg.com" in source:
            prepared_list = [xdl.prepare_cdn_download(source, folder, skip_existing=True)]
        else:
            prepared_list = xdl.prepare_tweet_downloads(source, folder, quality, skip_existing=True)
    except Exception as err:
        update_job(job_id, status="error", stage="失败", error=str(err))
        return

    if not prepared_list:
        update_job(job_id, status="error", stage="失败", error="这条帖没有视频")
        return

    primary = prepared_list[0]
    update_job(
        job_id,
        author=primary.author,
        tweet_id=primary.tweet_id,
        text=primary.text,
        filename=primary.dest.name,
        duration=primary.duration,
        quality=f"{primary.fmt.height}p" if primary.fmt.height else ("HLS" if xdl.is_hls_url(primary.fmt.url) else quality),
    )

    total_items = len(prepared_list)
    item_errors: list[str] = []
    for index, prepared in enumerate(prepared_list, 1):
        if job_cancelled(job_id):
            update_job(job_id, status="cancelled", stage="已取消")
            return
        stage = f"下载中 {index}/{total_items}" if total_items > 1 else "下载中"
        update_job(
            job_id,
            filename=prepared.dest.name,
            duration=prepared.duration,
            quality=f"{prepared.fmt.height}p" if prepared.fmt.height else ("HLS" if xdl.is_hls_url(prepared.fmt.url) else quality),
            status="downloading",
            stage="已跳过" if prepared.skipped else stage,
            percent=0,
        )
        if prepared.skipped:
            finish_item(job_id, prepared, skipped=True, final=(index == total_items))
            continue
        if xdl.is_huangguo_video_url(prepared.source):
            update_job(job_id, stage="刷新播放地址")
            try:
                episode = max(1, int(prepared.media_id or "1"))
            except ValueError:
                episode = 1
            prepared.fmt.url = xdl.refresh_huangguo_episode_url(prepared.source, episode)
        elif xdl.is_archives_url(prepared.source) and (prepared.fmt.container or "") != "image":
            update_job(job_id, stage="刷新播放地址")
            prepared = xdl.refresh_archive_prepared(prepared)
        if xdl.is_eve568_play_url(prepared.source):
            update_job(job_id, stage="刷新播放地址")
            prepared.fmt.url = xdl.refresh_eve568_media_url(prepared.source)
        last = {"t": 0.0}

        def on_progress(downloaded: int, total: int, speed: float, _last=last) -> None:
            now = time.time()
            if now - _last["t"] < 0.15 and downloaded != total:
                return
            _last["t"] = now
            eta = ((total - downloaded) / speed) if speed and total > downloaded else 0
            percent = int(downloaded * 100 / total) if total else 0
            update_job(
                job_id,
                downloaded=downloaded,
                total=total,
                speed=speed,
                eta=eta,
                percent=percent,
                status="downloading",
                stage=stage,
            )

        try:
            if xdl.is_eve568_play_url(prepared.source):
                xdl.download_with_urllib(
                    prepared.fmt.url,
                    prepared.dest,
                    on_progress=on_progress,
                    should_cancel=lambda: job_cancelled(job_id),
                    referer=prepared.source,
                    refresh_url=lambda src=prepared.source: xdl.refresh_eve568_media_url(src),
                )
            elif (prepared.fmt.container or "") == "image":
                xdl.download_image_url(
                    prepared.fmt.url,
                    prepared.dest,
                    referer=prepared.source,
                    on_progress=on_progress,
                    should_cancel=lambda: job_cancelled(job_id),
                )
            elif xdl.is_hls_url(prepared.fmt.url):
                refresh = None
                if xdl.is_huangguo_video_url(prepared.source):
                    try:
                        episode = max(1, int(prepared.media_id or "1"))
                    except ValueError:
                        episode = 1
                    refresh = lambda src=prepared.source, ep=episode: xdl.refresh_huangguo_episode_url(src, ep)
                elif xdl.is_huangguo_url(prepared.source):
                    try:
                        slot = max(0, int(prepared.media_id or "1") - 1)
                    except ValueError:
                        slot = 0
                    refresh = lambda src=prepared.source, index=slot: xdl.refresh_huangguo_media_url(src, index=index)
                xdl.download_hls(
                    prepared.fmt.url,
                    prepared.dest,
                    referer=prepared.source if (
                        xdl.is_archives_url(prepared.source) or xdl.is_huangguo_video_url(prepared.source)
                    ) else "",
                    on_progress=on_progress,
                    should_cancel=lambda: job_cancelled(job_id),
                    on_stage=lambda s: update_job(job_id, stage=s, status="downloading"),
                    alt_urls=getattr(prepared, "alt_urls", None),
                    refresh_url=refresh,
                )
            else:
                xdl.download_url(
                    prepared.fmt.url,
                    prepared.dest,
                    on_progress=on_progress,
                    should_cancel=lambda: job_cancelled(job_id),
                    prefer_urllib=True,
                    referer=prepared.source if (
                        xdl.is_archives_url(prepared.source) or xdl.is_huangguo_video_url(prepared.source)
                    ) else "",
                    on_stage=lambda s: update_job(job_id, stage=s, status="downloading"),
                    alt_urls=getattr(prepared, "alt_urls", None),
                )
            finish_item(job_id, prepared, skipped=False, final=(index == total_items))
        except xdl.Cancelled:
            if prepared.dest.exists():
                try:
                    prepared.dest.unlink()
                except OSError:
                    pass
            update_job(job_id, status="cancelled", stage="已取消")
            return
        except Exception as err:
            item_errors.append(f"{prepared.dest.name}: {err}")
            if index < total_items:
                update_job(job_id, error=str(err), stage=f"第 {index} 段失败，继续下一段")
                continue
            break
    if item_errors:
        done_ok = total_items - len(item_errors)
        if done_ok > 0:
            update_job(
                job_id,
                status="error",
                stage=f"完成 {done_ok}/{total_items} 段",
                error="；".join(item_errors),
            )
        else:
            update_job(job_id, status="error", stage="失败", error="；".join(item_errors))


def baidu_cli() -> Optional[str]:
    return xdl.find_tool("BaiduPCS-Go")


def baidu_status() -> dict[str, Any]:
    cli = baidu_cli()
    if not cli:
        return {"available": False, "user": "", "root": BAIDU_ROOT, "error": "未安装 BaiduPCS-Go"}
    try:
        out = subprocess.run([cli, "who"], capture_output=True, text=True, timeout=20).stdout
    except Exception as err:  # noqa: BLE001
        return {"available": False, "user": "", "root": BAIDU_ROOT, "error": str(err)}
    m = re.search(r"用户名:\s*([^,]+)", out)
    user = m.group(1).strip() if m else ""
    if not user:
        return {"available": False, "user": "", "root": BAIDU_ROOT, "error": "百度网盘未登录"}
    return {"available": True, "user": user, "root": BAIDU_ROOT, "error": ""}


def baidu_remote_size(cli: str, remote_path: str) -> int:
    out = subprocess.run([cli, "meta", remote_path], capture_output=True, text=True, timeout=60).stdout
    m = re.search(r"文件大小\s+(\d+),", out)
    return int(m.group(1)) if m else -1


def upload_to_baidu(job_id: str) -> None:
    with lock:
        job = dict(jobs.get(job_id) or {})
    rel = job.get("filename") or ""
    path = media_path(rel)
    if not path or not path.exists():
        update_job(job_id, status="error", stage="上传网盘失败", error=f"找不到本地文件: {rel}")
        return
    cli = baidu_cli()
    if not cli:
        update_job(job_id, status="error", stage="上传网盘失败", error="未安装 BaiduPCS-Go")
        return
    # Drama folders keep their local name; tweets fall back to the author.
    folder = path.parent.name if path.parent != out_dir().resolve() else (job.get("subdir") or "")
    if not folder:
        folder = str(job.get("author") or "").strip() or "X"
    folder = xdl.safe_filename(folder)
    dest_dir = f"{BAIDU_ROOT}/{folder}"
    remote_path = f"{dest_dir}/{path.name}"
    size = path.stat().st_size
    update_job(job_id, status="uploading", stage="上传网盘中", baidu_dest=dest_dir, error="")
    try:
        existing = baidu_remote_size(cli, remote_path)
        if existing != size:
            policy = "overwrite" if existing >= 0 else "skip"
            # upload fails with "文件不存在" when the target folder is missing
            subprocess.run([cli, "mkdir", dest_dir], capture_output=True, text=True, timeout=60)
            proc = subprocess.run(
                # --norapid: rapid upload needs STOKEN and fails with "获取用户uk错误"
                [cli, "upload", "--norapid", "--policy", policy, "--retry", "3", str(path), dest_dir],
                capture_output=True,
                text=True,
                timeout=6 * 3600,
            )
            existing = baidu_remote_size(cli, remote_path)
            if existing != size:
                lines = (proc.stdout + proc.stderr).replace("\r", "\n").splitlines()
                reasons = [ln.strip() for ln in lines if "错误" in ln or "error" in ln.lower()]
                detail = reasons[-1] if reasons else " / ".join(ln.strip() for ln in lines[-3:] if ln.strip())
                raise RuntimeError("上传网盘失败" + (f": {detail}" if detail else ""))
    except Exception as err:  # noqa: BLE001
        update_job(job_id, status="error", stage="上传网盘失败", error=str(err))
        return
    keep_local = not xdl.is_huangguo_video_url(str(job.get("source") or ""))
    deleted = False if keep_local else delete_local_after_baidu(path, rel)
    update_job(
        job_id,
        status="done",
        stage="已上传并删除本地" if deleted else "已上传网盘",
        filename=rel,
    )
    if deleted:
        publish({"type": "library"})


def delete_local_after_baidu(path: Path, rel: str) -> bool:
    """Remove the local episode after a verified Netdisk upload."""
    try:
        if path.exists():
            path.unlink()
        thumb = thumbs_dir() / f"{path.stem}.jpg"
        if thumb.exists():
            thumb.unlink()
        if rel:
            remove_library(rel)
        parent = path.parent
        if parent != out_dir().resolve() and parent.exists() and parent.is_dir():
            leftover = [p for p in parent.iterdir() if p.name not in {".DS_Store"}]
            if not leftover:
                parent.rmdir()
        log(f"已删本地 {rel or path.name}")
        return True
    except OSError as err:
        log(f"上传后删本地失败 {rel or path}: {err}")
        return False


def baidu_worker_loop() -> None:
    while not stop_worker.is_set():
        try:
            job_id = baidu_queue.get(timeout=0.5)
        except Empty:
            continue
        try:
            upload_to_baidu(job_id)
        except Exception as err:  # noqa: BLE001
            update_job(job_id, status="error", stage="上传网盘失败", error=str(err))


def worker_loop() -> None:
    global worker_busy
    while not stop_worker.is_set():
        nxt = None
        with lock:
            for job_id in reversed(job_order):
                job = jobs.get(job_id)
                if job and job["status"] == "queued":
                    nxt = dict(job)
                    job["status"] = "resolving"
                    break
        if not nxt:
            worker_busy = False
            time.sleep(0.15)
            continue
        worker_busy = True
        run_one(nxt)
        with lock:
            finished = dict(jobs.get(nxt["id"]) or {})
        if finished.get("baidu") and finished.get("status") in {"done", "skipped"}:
            update_job(finished["id"], status="uploading", stage="等待上传网盘")
            baidu_queue.put(finished["id"])


def enqueue(
    text: str,
    quality: str,
    baidu: bool = False,
    watch: bool = False,
    watch_urls: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    items = xdl.extract_all_inputs(text)
    expanded: list[str] = []
    seen: set[str] = set()
    for item in items:
        batch: list[tuple[str, str]] = [(item, "")]
        if item.startswith("http") and (xdl.is_huangguo_search_url(item) or xdl.is_huangguo_listing_url(item)):
            raise ValueError("黄果搜索/分类/榜单页请在界面里勾选剧集后再下载")
        if item.startswith("http") and xdl.is_eve568_search_url(item):
            batch = xdl.expand_eve568_search_jobs(item)
        elif item.startswith("http") and xdl.is_haijiao_author_url(item):
            batch = xdl.expand_haijiao_author_jobs(item)
        elif item.startswith("http") and xdl.is_huangguo_video_url(item):
            batch = xdl.expand_huangguo_video_jobs(item)
        for url, subdir in batch:
            if url not in seen:
                seen.add(url)
                expanded.append((url, subdir))
    if not expanded:
        raise ValueError("没有识别到推文链接、ID、archives、海角作者页、黄果短剧、eve568 链接或搜索关键词")
    created = [
        new_job(url, quality, subdir=subdir, baidu=bool(baidu))
        for url, subdir in expanded
    ]
    series: list[str] = []
    seen_series: set[str] = set()

    def _add_series(raw: str) -> None:
        if not raw or not xdl.is_huangguo_video_url(raw):
            return
        series_url = xdl.huangguo_series_url(raw)
        if series_url not in seen_series:
            seen_series.add(series_url)
            series.append(series_url)

    if watch:
        for item in items:
            _add_series(item)
    for raw in watch_urls or []:
        _add_series(str(raw).strip())
    if series:
        add_watches(series, quality=quality, baidu=True if watch or watch_urls else baidu)
    return created


def pick_folder() -> Optional[str]:
    if sys.platform != "darwin":
        return None
    proc = subprocess.run(
        [
            "osascript",
            "-e",
            'POSIX path of (choose folder with prompt "选择视频保存目录")',
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    path = proc.stdout.strip()
    return path or None


def reveal_in_finder(path: Path) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", "-R", str(path)], check=False)
    else:
        subprocess.run(["open", str(path.parent)], check=False)


def json_bytes(data: Any, status: int = 200) -> tuple[int, bytes, str]:
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    return status, body, "application/json; charset=utf-8"


def read_json(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address) -> None:  # noqa: ARG002
        err = sys.exc_info()[1]
        if isinstance(err, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server_version = "xdl/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        if "/api/events" in str(args[0] if args else ""):
            return
        log("%s - %s" % (self.address_string(), fmt % args))

    def _eve568_search(self, text: str, page: str) -> None:
        raw = (text or "").strip()
        if not raw:
            status, body, ctype = json_bytes({"ok": False, "error": "先输入关键词或 eve568 搜索链接"}, 400)
            return self._send(status, body, ctype)
        try:
            page_no = max(1, int(page or "1"))
        except ValueError:
            page_no = 1
        if raw.startswith("http") and xdl.is_eve568_search_url(raw):
            url = xdl.normalize_eve568_search_url(raw)
            xdl.remember_eve568_creds_from_text(raw)
        else:
            url = xdl.eve568_keyword_search_url(raw)
        try:
            result = xdl.search_eve568(url, page_no)
        except Exception as err:
            status, body, ctype = json_bytes({"ok": False, "error": str(err)}, 502)
            return self._send(status, body, ctype)
        status, body, ctype = json_bytes({"ok": True, **result})
        return self._send(status, body, ctype)

    def _huangguo_search(self, text: str, page: str) -> None:
        raw = (text or "").strip()
        if not raw:
            status, body, ctype = json_bytes({"ok": False, "error": "先输入关键词或搜索链接"}, 400)
            return self._send(status, body, ctype)
        try:
            page_no = max(1, int(page or "1"))
        except ValueError:
            page_no = 1
        if xdl.is_huangguo_listing_url(raw):
            try:
                result = xdl.search_huangguo_listing(raw, page_no)
            except Exception as err:
                status, body, ctype = json_bytes({"ok": False, "error": str(err)}, 502)
                return self._send(status, body, ctype)
            status, body, ctype = json_bytes({"ok": True, **result})
            return self._send(status, body, ctype)
        if raw.startswith("http") and xdl.is_huangguo_search_url(raw):
            url = xdl.normalize_huangguo_search_url(raw)
            if page_no > 1:
                url = re.sub(r"/\d+/$", "/", url) if re.search(r"/\d+/$", url) else url
                url = url.rstrip("/") + f"/{page_no}/"
        else:
            keyword = urllib.parse.quote(raw, safe="")
            url = f"https://huangguoai.com/search/video/{keyword}/"
            if page_no > 1:
                url += f"{page_no}/"
        try:
            result = xdl.search_huangguo(url)
        except Exception as err:
            status, body, ctype = json_bytes({"ok": False, "error": str(err)}, 502)
            return self._send(status, body, ctype)
        status, body, ctype = json_bytes({"ok": True, **result})
        return self._send(status, body, ctype)

    def _huangguo_cover(self, src: str) -> None:
        url = (src or "").strip()
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return self._send(400, b"bad cover", "text/plain")
        try:
            image = xdl.fetch_huangguo_image(url, timeout=20)
        except Exception:
            return self._send(404, b"cover failed", "text/plain")
        kind = "image/jpeg"
        if image[:8] == b"\x89PNG\r\n\x1a\n":
            kind = "image/png"
        elif image[:4] == b"RIFF":
            kind = "image/webp"
        return self._send(200, image, kind, {"Cache-Control": "public, max-age=86400"})

    def _send(self, status: int, body: bytes, content_type: str, extra: Optional[dict] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,DELETE,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path in {"/", "/index.html"}:
            return self._send_file(STATIC / "index.html", "text/html; charset=utf-8")
        if path.startswith("/web/"):
            return self._send_file(STATIC / path[len("/web/") :], None)
        if path in {"/app.js", "/style.css"}:
            return self._send_file(STATIC / path.lstrip("/"), None)
        if path == "/api/baidu-status":
            status, body, ctype = json_bytes({"ok": True, **baidu_status()})
            return self._send(status, body, ctype)
        if path == "/api/state":
            status, body, ctype = json_bytes(snapshot())
            return self._send(status, body, ctype)
        if path == "/api/events":
            return self._sse()
        if path.startswith("/media/"):
            return self._send_video(path[len("/media/") :])
        if path.startswith("/thumb/"):
            return self._send_thumb(path[len("/thumb/") :])
        if path == "/api/huangguo-search":
            query = parse_qs(parsed.query)
            text = (query.get("q") or query.get("url") or [""])[0]
            page = (query.get("page") or ["1"])[0]
            return self._huangguo_search(text, page)
        if path == "/api/eve568-search":
            query = parse_qs(parsed.query)
            text = (query.get("q") or query.get("url") or [""])[0]
            page = (query.get("page") or ["1"])[0]
            return self._eve568_search(text, page)
        if path.startswith("/api/huangguo-cover"):
            query = parse_qs(parsed.query)
            src = (query.get("url") or [""])[0]
            return self._huangguo_cover(src)
        self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        data = read_json(self)
        try:
            if path == "/api/huangguo-search":
                return self._huangguo_search(str(data.get("q") or data.get("url") or ""), str(data.get("page") or "1"))
            if path == "/api/eve568-search":
                return self._eve568_search(str(data.get("q") or data.get("url") or ""), str(data.get("page") or "1"))
            if path == "/api/download":
                quality = (data.get("quality") or settings["quality"] or "best").strip()
                text = data.get("text") or ""
                found = xdl.remember_eve568_creds_from_text(text)
                if found.get("u"):
                    _persist_eve568_creds(found)
                watch_urls = data.get("watch_urls") if isinstance(data.get("watch_urls"), list) else []
                watch_flag = bool(data.get("watch"))
                watch_list = [str(u).strip() for u in watch_urls if str(u).strip()]
                created = enqueue(
                    text,
                    quality,
                    baidu=bool(data.get("baidu")) or watch_flag or bool(watch_list),
                    watch=watch_flag,
                    watch_urls=watch_list,
                )
                status, body, ctype = json_bytes({"ok": True, "jobs": created})
                return self._send(status, body, ctype)
            if path == "/api/cancel":
                job_id = data.get("id") or ""
                with lock:
                    job = jobs.get(job_id)
                    if job:
                        job["cancel"] = True
                        if job["status"] == "queued":
                            job["status"] = "cancelled"
                            job["stage"] = "已取消"
                            snap = dict(job)
                        else:
                            snap = dict(job)
                    else:
                        snap = None
                if snap:
                    emit_job(snap)
                status, body, ctype = json_bytes({"ok": bool(snap)})
                return self._send(status, body, ctype)
            if path == "/api/settings":
                if data.get("out_dir"):
                    settings["out_dir"] = str(Path(data["out_dir"]).expanduser())
                    out_dir()
                if data.get("quality"):
                    settings["quality"] = str(data["quality"])
                if "watch_hour" in data:
                    try:
                        settings["watch_hour"] = min(23, max(0, int(data.get("watch_hour"))))
                    except (TypeError, ValueError) as err:
                        raise ValueError("追剧检测小时须为 0–23") from err
                if "watch_enabled" in data:
                    settings["watch_enabled"] = bool(data.get("watch_enabled"))
                if "proxy" in data:
                    apply_proxy(str(data.get("proxy") or "system"))
                for key in ("eve568_u", "eve568_n", "eve568_s", "eve568_origin", "xh_login_id", "xh_password"):
                    if key in data:
                        settings[key] = str(data.get(key) or "")
                xdl.set_eve568_account(
                    login_id=settings.get("xh_login_id") or "",
                    password=settings.get("xh_password") or "",
                )
                if settings.get("eve568_u") and settings.get("eve568_n") and settings.get("eve568_s"):
                    xdl.set_eve568_creds(
                        {
                            "u": settings.get("eve568_u") or "",
                            "n": settings.get("eve568_n") or "",
                            "s": settings.get("eve568_s") or "",
                            "origin": settings.get("eve568_origin") or "",
                        }
                    )
                persist_settings()
                status, body, ctype = json_bytes({"ok": True, "settings": public_settings()})
                return self._send(status, body, ctype)
            if path == "/api/proxy-test":
                if "proxy" in data:
                    apply_proxy(str(data.get("proxy") or "system"))
                result = xdl.test_proxy()
                status, body, ctype = json_bytes({"ok": True, "settings": public_settings(), "test": result})
                return self._send(status, body, ctype)
            if path == "/api/pick-dir":
                picked = pick_folder()
                if picked:
                    settings["out_dir"] = picked.rstrip("/")
                    out_dir()
                    persist_settings()
                status, body, ctype = json_bytes({"ok": bool(picked), "out_dir": settings["out_dir"]})
                return self._send(status, body, ctype)
            if path == "/api/open":
                filename = data.get("filename") or ""
                folder = data.get("folder")
                if folder:
                    reveal_in_finder(out_dir())
                elif filename:
                    target = media_path(filename) or (out_dir() / Path(filename).name)
                    reveal_in_finder(target)
                else:
                    reveal_in_finder(out_dir())
                status, body, ctype = json_bytes({"ok": True})
                return self._send(status, body, ctype)
            if path == "/api/delete":
                filename = (data.get("filename") or "").replace("\\", "/").lstrip("/")
                target = media_path(filename)
                if filename and target and target.exists():
                    target.unlink()
                thumb = thumbs_dir() / f"{Path(filename).stem}.jpg"
                if thumb.exists():
                    thumb.unlink()
                remove_library(filename)
                publish({"type": "library"})
                status, body, ctype = json_bytes({"ok": True})
                return self._send(status, body, ctype)
            if path == "/api/retry-failed":
                ids = data.get("ids") if isinstance(data.get("ids"), list) else None
                if data.get("id") and not ids:
                    ids = [data.get("id")]
                created = retry_failed_jobs(ids)
                status, body, ctype = json_bytes({"ok": True, "jobs": created, "count": len(created)})
                return self._send(status, body, ctype)
            if path == "/api/watch":
                action = str(data.get("action") or "").strip()
                urls = data.get("urls") if isinstance(data.get("urls"), list) else []
                if data.get("url") and not urls:
                    urls = [data.get("url")]
                urls = [str(u).strip() for u in urls if str(u).strip()]
                if action == "add":
                    created = add_watches(
                        urls,
                        quality=str(data.get("quality") or settings.get("quality") or "best"),
                        baidu=True if "baidu" not in data else bool(data.get("baidu")),
                    )
                    status, body, ctype = json_bytes({"ok": True, "watches": public_watches(), "added": created})
                    return self._send(status, body, ctype)
                if action == "remove":
                    if not urls:
                        raise ValueError("请指定要取消追剧的链接")
                    for url in urls:
                        remove_watch(url)
                    status, body, ctype = json_bytes({"ok": True, "watches": public_watches()})
                    return self._send(status, body, ctype)
                if action == "update":
                    if not urls:
                        raise ValueError("请指定要更新的追剧")
                    fields: dict[str, Any] = {}
                    if "enabled" in data:
                        fields["enabled"] = data.get("enabled")
                    if "baidu" in data:
                        fields["baidu"] = data.get("baidu")
                    if data.get("quality"):
                        fields["quality"] = data.get("quality")
                    snap = update_watch(urls[0], **fields)
                    status, body, ctype = json_bytes({"ok": True, "watch": snap, "watches": public_watches()})
                    return self._send(status, body, ctype)
                if action == "check":
                    result = check_watches(
                        urls=urls or None,
                        recheck_complete=bool(data.get("recheck")),
                    )
                    status, body, ctype = json_bytes(result)
                    return self._send(status, body, ctype)
                if action == "install-service":
                    port = int(data.get("port") or bound_port or 50000)
                    result = install_background_service(port)
                    snap = public_settings()
                    snap["service"] = result
                    status, body, ctype = json_bytes({"ok": True, "service": result, "settings": snap})
                    return self._send(status, body, ctype)
                if action == "uninstall-service":
                    result = uninstall_background_service()
                    status, body, ctype = json_bytes({"ok": True, "service": result, "settings": public_settings()})
                    return self._send(status, body, ctype)
                raise ValueError("未知追剧操作")
            if path == "/api/clear-done":
                with lock:
                    keep_ids = [
                        i
                        for i in job_order
                        if jobs.get(i, {}).get("status") in {"queued", "resolving", "downloading", "uploading"}
                    ]
                    keep = set(keep_ids)
                    for i in list(jobs):
                        if i not in keep:
                            jobs.pop(i, None)
                    job_order[:] = keep_ids
                publish({"type": "jobs-cleared"})
                status, body, ctype = json_bytes({"ok": True})
                return self._send(status, body, ctype)
        except ValueError as err:
            status, body, ctype = json_bytes({"ok": False, "error": str(err)}, 400)
            return self._send(status, body, ctype)
        except Exception as err:
            status, body, ctype = json_bytes({"ok": False, "error": str(err)}, 500)
            return self._send(status, body, ctype)
        self._send(404, b"not found", "text/plain")

    def _sse(self) -> None:
        q: Queue = Queue(maxsize=200)
        with lock:
            subscribers.append(q)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        hello = json.dumps({"type": "hello", "state": snapshot()}, ensure_ascii=False)
        try:
            self.wfile.write(f"data: {hello}\n\n".encode("utf-8"))
            self.wfile.flush()
            while True:
                try:
                    payload = q.get(timeout=15)
                    self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                except Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with lock:
                if q in subscribers:
                    subscribers.remove(q)

    def _send_file(self, path: Path, content_type: Optional[str]) -> None:
        path = path.resolve()
        try:
            path.relative_to(STATIC.resolve())
        except ValueError:
            self._send(403, b"forbidden", "text/plain")
            return
        if not path.exists() or not path.is_file():
            self._send(404, b"not found", "text/plain")
            return
        ctype = content_type or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        extra = {"Cache-Control": "no-store"} if path.suffix in {".css", ".js", ".html"} else None
        self._send(200, path.read_bytes(), ctype, extra)

    def _send_thumb(self, name: str) -> None:
        rel = unquote(name).replace("\\", "/").lstrip("/")
        parts = Path(rel).parts
        if parts[:1] == ("watches",) and len(parts) == 2:
            path = watch_covers_dir() / Path(parts[1]).name
        else:
            path = thumbs_dir() / Path(rel).name
        if not path.exists() or not path.is_file():
            self._send(404, b"", "image/jpeg")
            return
        kind = "image/jpeg"
        raw = path.read_bytes()
        if raw[:8] == b"\x89PNG\r\n\x1a\n":
            kind = "image/png"
        elif raw[:4] == b"RIFF":
            kind = "image/webp"
        self._send(200, raw, kind, {"Cache-Control": "public, max-age=86400"})

    def _send_video(self, name: str) -> None:
        rel = unquote(name).replace("\\", "/").lstrip("/")
        path = media_path(rel)
        if not path or not path.exists() or not path.is_file():
            self._send(404, b"not found", "text/plain")
            return
        size = path.stat().st_size
        ctype = "video/mp4"
        range_header = self.headers.get("Range")
        if not range_header:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            try:
                with open(path, "rb") as fh:
                    shutil.copyfileobj(fh, self.wfile)
            except (BrokenPipeError, ConnectionResetError):
                return
            return
        unit, _, spec = range_header.partition("=")
        if unit != "bytes" or not spec:
            self._send(416, b"", "text/plain")
            return
        start_s, _, end_s = spec.partition("-")
        try:
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else size - 1
        except ValueError:
            self._send(416, b"", "text/plain")
            return
        end = min(end, size - 1)
        if start > end or start < 0:
            self._send(416, b"", "text/plain")
            return
        length = end - start + 1
        self.send_response(206)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        try:
            with open(path, "rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(1024 * 256, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            return


def serve(
    port: int = 50000,
    out_dir_value: str = "downloads",
    proxy: Optional[str] = None,
    daemon: bool = False,
    open_browser: Optional[bool] = None,
) -> int:
    global bound_port
    xdl.ensure_tool_path()
    cli_out = None if out_dir_value in {"downloads", str(DEFAULT_OUT)} else str(Path(out_dir_value).expanduser())
    load_persisted_settings(cli_out=cli_out, cli_proxy=proxy)
    out_dir()
    persist_settings()
    scan_library()
    worker = threading.Thread(target=worker_loop, name="xdl-worker", daemon=True)
    worker.start()
    threading.Thread(target=baidu_worker_loop, name="xdl-baidu", daemon=True).start()
    threading.Thread(target=watch_loop, name="xdl-watch", daemon=True).start()
    threading.Thread(target=warmup_watch_covers, name="xdl-watch-covers", daemon=True).start()

    httpd = None
    bound = port
    last_err: Optional[Exception] = None
    candidates = [port] if daemon else list(range(port, port + 20))
    for candidate in candidates:
        try:
            httpd = Server(("127.0.0.1", candidate), Handler)
            bound = candidate
            break
        except OSError as err:
            last_err = err
            httpd = None
    if httpd is None:
        raise RuntimeError(f"无法绑定端口 {port}: {last_err}")
    bound_port = bound

    url = f"http://127.0.0.1:{bound}"
    log(f"视频下载器    {url}")
    log(f"保存目录      {out_dir()}")
    log(f"代理          {xdl.proxy_status()['label']}")
    if daemon:
        log("后台常驻：关浏览器也会继续追剧、下载、上传")
    should_open = open_browser if open_browser is not None else (not daemon)
    if should_open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("已关闭")
    finally:
        stop_worker.set()
        httpd.server_close()
        bound_port = None
        if sys.platform == "darwin" and LAUNCH_PLIST.exists():
            try:
                if not service_status().get("running"):
                    load_background_service()
                    log("当前窗口已关，后台服务已接管")
            except Exception as err:  # noqa: BLE001
                log(f"后台服务接管失败: {err}")
    return 0


if __name__ == "__main__":
    serve()
