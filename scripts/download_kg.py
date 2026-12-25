#!/usr/bin/env python3
"""Resumable downloader for https://bike-csecu.com/knowledgegraph/ Turtle files."""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE_URL = "https://bike-csecu.com/knowledgegraph/"
STANDARD_EXTRA_FILES = {
    "datasets/socioeconomic/abox/HouseByAdm5ResElectricity.ttl",
}
USER_AGENT = "BDAISearch/0.1 (BIKE-CSECU Research)"
HREF_RE = re.compile(r'href="([^"]+)"', re.IGNORECASE)

_print_lock = threading.Lock()


def log(msg: str) -> None:
    with _print_lock:
        print(msg, flush=True)


def fetch_listing(url: str, timeout: int = 20) -> list[str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        html = resp.read().decode("utf-8", errors="replace")
    links: list[str] = []
    for href in HREF_RE.findall(html):
        if href.startswith("?") or href.startswith("/") or href.startswith("http"):
            continue
        if href in ("../", "./"):
            continue
        links.append(href)
    return links


def discover_ttl_files(base_url: str = BASE_URL) -> list[str]:
    """Recursively crawl Apache listings strictly under base_url."""
    discovered: list[str] = []
    visited: set[str] = set()

    def crawl(url: str) -> None:
        if url in visited:
            return
        visited.add(url)
        try:
            entries = fetch_listing(url)
        except Exception as exc:
            log(f"[WARN] Failed listing {url}: {exc}")
            return
        for entry in entries:
            full = urllib.parse.urljoin(url, entry)
            if not full.startswith(base_url):
                continue
            if entry.endswith("/"):
                crawl(full)
            elif entry.lower().endswith(".ttl"):
                rel = full[len(base_url):]
                discovered.append(urllib.parse.unquote(rel))

    crawl(base_url)
    discovered.sort()
    return discovered


def filter_by_tier(rel_paths: list[str], tier: str) -> list[str]:
    if tier == "all":
        return rel_paths
    selected: list[str] = []
    for rel in rel_paths:
        lower = rel.lower()
        is_core = lower.startswith("dimensions/") or lower.endswith("/tbox.ttl") or lower == "tbox.ttl"
        if is_core:
            selected.append(rel)
        elif tier == "standard" and rel in STANDARD_EXTRA_FILES:
            selected.append(rel)
    return selected


def select_datasets(rel_paths: list[str], names: list[str]) -> list[str]:
    """The record files of the named datasets, e.g. PopByAdm5ResSex."""
    available = {Path(rel).stem: rel for rel in rel_paths if rel.startswith("datasets/") and "/abox/" in rel}
    unknown = sorted(set(names) - available.keys())
    if unknown:
        raise SystemExit(f"No such dataset: {', '.join(unknown)}. Available: {', '.join(sorted(available))}")
    return [available[name] for name in dict.fromkeys(names)]


def remote_info(url: str, timeout: int = 15) -> tuple[int | None, str]:
    """Size and Last-Modified of a remote file, as far as the server tells."""
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            val = resp.headers.get("Content-Length")
            return (int(val) if val and val.isdigit() else None, resp.headers.get("Last-Modified") or "")
    except Exception:
        return (None, "")


def download_one(rel: str, dest_dir: Path, base_url: str = BASE_URL, retries: int = 8) -> tuple[str, str, int]:
    """Fetch one file. An interrupted download continues from its .part file, also on a later run."""
    url = base_url + urllib.parse.quote(rel)
    target = dest_dir / rel
    target.parent.mkdir(parents=True, exist_ok=True)

    remote_size, modified = remote_info(url)
    # The version is part of the name, so a copy of an older version is never continued.
    version = re.sub(r"\W", "", modified)
    part = target.with_name(f"{target.name}.{version}.part")
    if target.exists() and remote_size is not None and target.stat().st_size == remote_size:
        return (rel, "skipped", remote_size)

    failures = 0
    while True:
        have = part.stat().st_size if part.exists() else 0
        try:
            size = fetch_into(url, part, have, modified)
            os.replace(part, target)
            return (rel, "downloaded", size)
        except Exception as exc:
            # Only attempts that got nowhere count, so a long download survives many short drops.
            progressed = part.exists() and part.stat().st_size > have
            failures = 0 if progressed else failures + 1
            if failures >= retries:
                log(f"[ERR] {rel}: {exc} (run again to continue)")
                return (rel, "failed", 0)
            time.sleep(1.5 * (failures + 1))


def fetch_into(url: str, part: Path, have: int, modified: str) -> int:
    """Append the rest of `url` to `part`, which holds its first `have` bytes. Returns the full size."""
    headers = {"User-Agent": USER_AGENT}
    if have and modified:
        # The server sends the whole file instead if it has changed meanwhile.
        headers |= {"Range": f"bytes={have}-", "If-Range": modified}
    try:
        resp = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60)
    except urllib.error.HTTPError as exc:
        if exc.code == 416:  # the partial copy is as long as the file or longer: start over
            part.unlink(missing_ok=True)
        raise
    with resp:
        if resp.status != 206:
            have = 0
        length = resp.headers.get("Content-Length")
        size = have + int(length) if length and length.isdigit() else None
        written = have
        with open(part, "ab" if have else "wb") as fh:
            while chunk := resp.read(1024 * 256):
                fh.write(chunk)
                written += len(chunk)
    if size is not None and written != size:
        raise OSError(f"Incomplete download: got {written}, expected {size}")
    return written


def fmt_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{size:.1f} GB"


def main() -> int:
    parser = argparse.ArgumentParser(description="Download BIKE-CSECU /knowledgegraph/ Turtle files.")
    parser.add_argument(
        "--tier",
        choices=("core", "standard", "all"),
        default="standard",
        help="core: dimensions + tbox; standard: core + HouseByAdm5ResElectricity.ttl; all: everything (~6.3 GB).",
    )
    parser.add_argument(
        "--dataset", nargs="+", metavar="NAME", help="Download only these datasets' record files, ignoring --tier."
    )
    parser.add_argument("--dest", default="data/kg", help="Destination directory (default: data/kg)")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent downloads (default: 4)")
    args = parser.parse_args()

    dest_dir = Path(args.dest)
    dest_dir.mkdir(parents=True, exist_ok=True)

    log(f"Discovering .ttl files under {BASE_URL} ...")
    all_files = discover_ttl_files(BASE_URL)
    selected = select_datasets(all_files, args.dataset) if args.dataset else filter_by_tier(all_files, args.tier)
    choice = "--dataset" if args.dataset else f"tier '{args.tier}'"
    log(f"Found {len(all_files)} total .ttl files; {choice} selected {len(selected)} files.")

    downloaded = 0
    skipped = 0
    failed = 0
    total_bytes = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(download_one, rel, dest_dir): rel for rel in selected}
        for idx, fut in enumerate(concurrent.futures.as_completed(futures), start=1):
            rel, status, nbytes = fut.result()
            total_bytes += nbytes
            if status == "downloaded":
                downloaded += 1
                log(f"[{idx}/{len(selected)}] OK   {fmt_bytes(nbytes):>9}  {rel}")
            elif status == "skipped":
                skipped += 1
                log(f"[{idx}/{len(selected)}] SKIP {fmt_bytes(nbytes):>9}  {rel}")
            else:
                failed += 1
                log(f"[{idx}/{len(selected)}] FAIL {'-':>9}  {rel}")

    log(
        f"Done. downloaded={downloaded}, skipped={skipped}, failed={failed}, "
        f"total_size={fmt_bytes(total_bytes)}, dest={dest_dir}"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
