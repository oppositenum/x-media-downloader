#!/usr/bin/env python3
"""Sync downloaded AI 漫剧 episodes to Baidu Netdisk, one folder per drama.

    downloads/<剧名>/<剧名>-<id>-epNN.mp4  ->  /AI 漫剧/<剧名>/

Requires BaiduPCS-Go logged in. Default is a dry run; pass --upload to upload.
Episodes already present remotely (same filename) are skipped.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

EPISODE_RE = re.compile(r"-\d+-ep\d+\.mp4$")
EPISODE_ID_RE = re.compile(r"-(\d+)-ep(\d+)\.mp4$", re.I)
TREE_ITEM_RE = re.compile(r"^((?:│   |    )*)[├└]── (.+)$")
LS_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s+")
PCS = "BaiduPCS-Go"
INDEX_JSON = "追剧汇总.json"
INDEX_TXT = "追剧汇总.txt"
DONE_MARK = "完结.txt"
INDEX_NAMES = {INDEX_JSON, INDEX_TXT, DONE_MARK}


def remote_tree(root: str, timeout: int = 180) -> dict[str, set[str]]:
    """Return {drama_dir: {filenames}} for the remote root (one level deep)."""
    proc = subprocess.run([PCS, "tree", root], capture_output=True, text=True, timeout=timeout)
    out = proc.stdout or ""
    if proc.returncode not in (0, None) and not out.strip():
        err = (proc.stderr or "").strip() or f"BaiduPCS-Go tree 失败 ({proc.returncode})"
        raise RuntimeError(err)
    result: dict[str, set[str]] = {}
    current = None
    for line in out.splitlines():
        m = TREE_ITEM_RE.match(line)
        if not m:
            continue
        depth = len(m.group(1)) // 4
        name = m.group(2).strip()
        if depth == 0 and name.endswith("/"):
            current = name[:-1]
            result.setdefault(current, set())
        elif depth == 1 and current is not None and not name.endswith("/"):
            result[current].add(name)
    return result


def run_pcs(args: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run([PCS, *args], capture_output=True, text=True, timeout=timeout)


def remote_ls(path: str, timeout: int = 120) -> list[dict[str, Any]]:
    """List one directory: [{name, is_dir}]."""
    proc = run_pcs(["ls", path], timeout=timeout)
    out = proc.stdout or ""
    if proc.returncode not in (0, None) and not out.strip():
        err = (proc.stderr or "").strip() or f"BaiduPCS-Go ls 失败 ({proc.returncode})"
        raise RuntimeError(err)
    items: list[dict[str, Any]] = []
    for line in out.splitlines():
        m = LS_DATE_RE.search(line)
        if not m:
            continue
        raw = line[m.end():].strip()
        if not raw or raw.startswith("文件"):
            continue
        is_dir = raw.endswith("/")
        name = raw[:-1].rstrip() if is_dir else raw
        if name:
            items.append({"name": name, "is_dir": is_dir})
    return items


def remote_dir_names(root: str) -> list[str]:
    return [item["name"] for item in remote_ls(root) if item.get("is_dir")]


def remote_folder_files(root: str, folder: str, timeout: int = 120) -> set[str]:
    path = f"{root.rstrip('/')}/{folder}"
    return {item["name"] for item in remote_ls(path, timeout=timeout) if not item.get("is_dir")}


def download_to_dir(remote: str, dest_dir: Path, timeout: int = 120) -> Optional[Path]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    proc = run_pcs(["download", "--saveto", str(dest_dir), "--ow", remote], timeout=timeout)
    name = Path(remote).name
    target = dest_dir / name
    if target.exists():
        return target
    found = list(dest_dir.rglob(name))
    if found:
        return found[0]
    err = (proc.stderr or proc.stdout or "").strip()
    if "不存在" in err or "not exist" in err.lower():
        return None
    if proc.returncode not in (0, None):
        raise RuntimeError(err or f"下载失败 {remote}")
    return None


def upload_file(local: Path, remote_dir: str, timeout: int = 120) -> None:
    run_pcs(["mkdir", remote_dir], timeout=60)
    proc = run_pcs(
        ["upload", "--norapid", "-l", "1", "--policy", "overwrite", str(local), remote_dir],
        timeout=timeout,
    )
    if proc.returncode not in (0, None):
        detail = (proc.stderr or proc.stdout or "").strip()
        if detail and "成功" not in detail and "完成" not in detail:
            raise RuntimeError(detail or f"上传失败 {local.name}")


def remove_remote(path: str) -> None:
    run_pcs(["rm", path], timeout=60)


def empty_watch_index() -> dict[str, Any]:
    return {"version": 1, "updated": "", "series": {}}


def parse_watch_index(raw: str) -> dict[str, Any]:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("追剧汇总格式不对")
    series_raw = data.get("series") if isinstance(data.get("series"), dict) else {}
    series: dict[str, dict[str, Any]] = {}
    for key, rec in series_raw.items():
        if not isinstance(rec, dict):
            continue
        vid = str(rec.get("video_id") or key).strip()
        if not vid:
            continue
        status = str(rec.get("status") or "updating")
        if status not in {"complete", "updating"}:
            status = "updating"
        series[vid] = {
            "video_id": vid,
            "title": str(rec.get("title") or ""),
            "folder": str(rec.get("folder") or ""),
            "status": status,
            "cloud": int(rec.get("cloud") or 0),
            "total": int(rec.get("total") or 0),
            "listed": int(rec.get("listed") or 0),
            "badge": str(rec.get("badge") or ""),
            "checked": str(rec.get("checked") or ""),
        }
    return {"version": 1, "updated": str(data.get("updated") or ""), "series": series}


def format_index_txt(index: dict[str, Any]) -> str:
    series = list((index.get("series") or {}).values())
    complete = [rec for rec in series if rec.get("status") == "complete"]
    updating = [rec for rec in series if rec.get("status") != "complete"]
    lines = [
        f"更新时间 {index.get('updated') or '-'}",
        f"全集 {len(complete)} 部 · 更新中 {len(updating)} 部",
        "",
        "【全集】下次检测会跳过",
    ]
    if complete:
        for rec in sorted(complete, key=lambda x: str(x.get("title") or x.get("video_id"))):
            badge = rec.get("badge") or "已完结"
            cloud = rec.get("cloud") or 0
            total = rec.get("total") or cloud
            lines.append(f"- {rec.get('title') or rec.get('video_id')}  {badge}  网盘{cloud}/{total}")
    else:
        lines.append("- （还没有）")
    lines += ["", "【更新中】每次检测会对照黄果补缺"]
    if updating:
        for rec in sorted(updating, key=lambda x: str(x.get("title") or x.get("video_id"))):
            badge = rec.get("badge") or "连载中"
            cloud = rec.get("cloud") or 0
            total = rec.get("total") or "?"
            lines.append(f"- {rec.get('title') or rec.get('video_id')}  {badge}  网盘{cloud}/{total}")
    else:
        lines.append("- （还没有）")
    lines.append("")
    return "\n".join(lines)


def load_watch_index(root: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="xdl-index-") as tmp:
        got = download_to_dir(f"{root.rstrip('/')}/{INDEX_JSON}", Path(tmp))
        if got is None:
            return empty_watch_index()
        return parse_watch_index(got.read_text(encoding="utf-8"))


def save_watch_index(root: str, index: dict[str, Any]) -> None:
    payload = {
        "version": 1,
        "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "series": index.get("series") or {},
    }
    payload["updated"] = payload["updated"]
    index["updated"] = payload["updated"]
    with tempfile.TemporaryDirectory(prefix="xdl-index-") as tmp:
        folder = Path(tmp)
        json_path = folder / INDEX_JSON
        txt_path = folder / INDEX_TXT
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        txt_path.write_text(format_index_txt(payload), encoding="utf-8")
        upload_file(json_path, root)
        upload_file(txt_path, root)


def write_done_marker(root: str, folder: str, rec: dict[str, Any]) -> None:
    if not folder:
        return
    dest = f"{root.rstrip('/')}/{folder}"
    lines = [
        "完结",
        str(rec.get("badge") or "已完结"),
        f"网盘 {rec.get('cloud') or 0}/{rec.get('total') or rec.get('cloud') or 0}",
        str(rec.get("checked") or time.strftime("%Y-%m-%d")),
        "",
    ]
    with tempfile.TemporaryDirectory(prefix="xdl-done-") as tmp:
        path = Path(tmp) / DONE_MARK
        path.write_text("\n".join(lines), encoding="utf-8")
        upload_file(path, dest)


def complete_folders(index: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for rec in (index.get("series") or {}).values():
        if rec.get("status") == "complete" and rec.get("folder"):
            names.add(str(rec["folder"]))
    return names


def complete_ids(index: dict[str, Any]) -> set[str]:
    return {
        str(rec.get("video_id"))
        for rec in (index.get("series") or {}).values()
        if rec.get("status") == "complete" and rec.get("video_id")
    }


def folders_to_scan(
    dir_names: list[str],
    index: dict[str, Any],
    extra: Optional[set[str]] = None,
) -> list[str]:
    skip = complete_folders(index)
    keep = extra or set()
    return [name for name in dir_names if name and (name not in skip or name in keep)]


def series_from_cloud_tree(tree: dict[str, set[str]]) -> list[dict[str, Any]]:
    """One record per Huangguo video id found in `/AI 漫剧/` filenames."""
    by_id: dict[str, dict[str, Any]] = {}
    for folder, names in (tree or {}).items():
        for name in names:
            m = EPISODE_ID_RE.search(name)
            if not m:
                continue
            vid = m.group(1)
            title = (name[: m.start()].rstrip("- ") or folder).strip()
            rec = by_id.setdefault(
                vid,
                {"video_id": vid, "title": title or folder, "folder": folder, "cloud": 0},
            )
            rec["cloud"] = int(rec.get("cloud") or 0) + 1
            if title and (not rec.get("title") or str(rec.get("title")).startswith("黄果短剧-")):
                rec["title"] = title
    return list(by_id.values())


def episode_ids_from_tree(tree: dict[str, set[str]], video_id: str) -> list[int]:
    """Episode numbers already on Netdisk for this Huangguo video id."""
    vid = str(video_id or "").strip()
    if not vid:
        return []
    found: set[int] = set()
    for names in (tree or {}).values():
        for name in names:
            m = EPISODE_ID_RE.search(name)
            if m and m.group(1) == vid:
                found.add(int(m.group(2)))
    return sorted(found)


def remote_episode_ids(root: str, video_id: str, tree: Optional[dict[str, set[str]]] = None) -> list[int]:
    return episode_ids_from_tree(tree if tree is not None else remote_tree(root), video_id)


def remote_sizes(paths: list[str]) -> dict[str, int]:
    """Exact byte sizes for remote files via `meta` (accepts many paths)."""
    sizes: dict[str, int] = {}
    for i in range(0, len(paths), 50):
        out = subprocess.run([PCS, "meta", *paths[i:i + 50]], capture_output=True, text=True).stdout
        cur = None
        for line in out.splitlines():
            m = re.match(r"\s*文件路径\s+(.+?)\s*$", line)
            if m:
                cur = m.group(1)
                continue
            m = re.match(r"\s*文件大小\s+(\d+),", line)
            if m and cur:
                sizes[cur] = int(m.group(1))
                cur = None
    return sizes


def local_episodes(downloads: Path) -> dict[str, list[Path]]:
    dramas: dict[str, list[Path]] = {}
    for d in sorted(p for p in downloads.iterdir() if p.is_dir()):
        eps = sorted(f for f in d.iterdir() if f.is_file() and EPISODE_RE.search(f.name))
        if eps:
            dramas[d.name] = eps
    return dramas


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--downloads", default=str(Path(__file__).parent / "downloads"))
    ap.add_argument("--remote-root", default="/AI 漫剧")
    ap.add_argument("--upload", action="store_true", help="actually upload (default: dry run)")
    ap.add_argument("--only", nargs="*", help="limit to these drama names")
    args = ap.parse_args()

    remote = remote_tree(args.remote_root)
    local = local_episodes(Path(args.downloads))
    if args.only:
        local = {k: v for k, v in local.items() if k in set(args.only)}

    existing = [f"{args.remote_root}/{d}/{f.name}" for d, eps in local.items()
                for f in eps if f.name in remote.get(d, set())]
    sizes = remote_sizes(existing)

    # plan entries: (drama, files, policy)
    plan: list[tuple[str, list[Path], str]] = []
    total_bytes = 0
    for drama, eps in local.items():
        have = remote.get(drama, set())
        missing = [f for f in eps if f.name not in have]
        bad = [f for f in eps if f.name in have
               and sizes.get(f"{args.remote_root}/{drama}/{f.name}") != f.stat().st_size]
        for files, policy in ((missing, "skip"), (bad, "overwrite")):
            if files:
                plan.append((drama, files, policy))
                total_bytes += sum(f.stat().st_size for f in files)
        parts = []
        if missing:
            parts.append(f"{'新建' if drama not in remote else '补传'} {len(missing)} 集")
        if bad:
            parts.append(f"大小不一致重传 {len(bad)} 集: " + ", ".join(f.name for f in bad))
        print(f"{drama}: 本地 {len(eps)} / 网盘 {len(have)} -> {'; '.join(parts) or '已同步(大小一致)'}")

    n_files = sum(len(t) for _, t, _ in plan)
    print(f"\n待上传: {len({d for d, _, _ in plan})} 部剧, {n_files} 集, {total_bytes / 1024**3:.1f} GB")
    if not args.upload or not plan:
        if plan:
            print("(dry run — 加 --upload 开始上传)")
        return 0

    failed = []
    for drama, todo, policy in plan:
        dest = f"{args.remote_root}/{drama}"
        print(f"\n==> {dest} ({len(todo)} 集, {policy})", flush=True)
        # BaiduPCS-Go upload fails with "文件不存在" if the target dir is missing.
        subprocess.run([PCS, "mkdir", dest], capture_output=True)
        # --norapid: rapid upload needs STOKEN ("获取用户uk错误"); -l 1 avoids rate limits.
        subprocess.run([PCS, "upload", "--norapid", "-l", "1", "--policy", policy, *map(str, todo), dest])
        # Exit code is unreliable; verify by remote size instead.
        got = remote_sizes([f"{dest}/{f.name}" for f in todo])
        bad = [f.name for f in todo if got.get(f"{dest}/{f.name}") != f.stat().st_size]
        if bad:
            failed.append(f"{drama} ({len(bad)} 集)")
    if failed:
        print("\n上传失败:", ", ".join(failed))
        return 1
    print("\n全部完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
