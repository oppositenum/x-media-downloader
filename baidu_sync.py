#!/usr/bin/env python3
"""Sync downloaded AI 漫剧 episodes to Baidu Netdisk, one folder per drama.

    downloads/<剧名>/<剧名>-<id>-epNN.mp4  ->  /AI 漫剧/<剧名>/

Requires BaiduPCS-Go logged in. Default is a dry run; pass --upload to upload.
Episodes already present remotely (same filename) are skipped.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

EPISODE_RE = re.compile(r"-\d+-ep\d+\.mp4$")
TREE_ITEM_RE = re.compile(r"^((?:│   |    )*)[├└]── (.+)$")
PCS = "BaiduPCS-Go"


def remote_tree(root: str) -> dict[str, set[str]]:
    """Return {drama_dir: {filenames}} for the remote root (one level deep)."""
    out = subprocess.run([PCS, "tree", root], capture_output=True, text=True).stdout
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
