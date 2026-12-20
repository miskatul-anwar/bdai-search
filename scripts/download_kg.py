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
USER_AGENT = "EntityTorch/0.1 (BIKE-CSECU Research)"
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


def remote_content_length(url: str, timeout: int = 15) -> int | None:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            val = resp.headers.get("Content-Length")
            return int(val) if val and val.isdigit() else None
    except Exception:
        return None


def download_one(rel: str, dest_dir: Path, base_url: str = BASE_URL, retries: int = 3) -> tuple[str, str, int]:
    url = base_url + urllib.parse.quote(rel)
    target = dest_dir / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")

    remote_size = remote_content_length(url)
    if target.exists() and remote_size is not None and target.stat().st_size == remote_size:
        return (rel, "skipped", remote_size)

    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as resp:
                expected = resp.headers.get("Content-Length")
                expected_int = int(expected) if expected and expected.isdigit() else remote_size
                written = 0
                with open(part, "wb") as fh:
                    while True:
                        chunk = resp.read(1024 * 256)
                        if not chunk:
                            break
                        fh.write(chunk)
                        written += len(chunk)
            if expected_int is not None and written != expected_int:
                raise IOError(f"Incomplete download: got {written}, expected {expected_int}")
            os.replace(part, target)
            return (rel, "downloaded", written)
        except Exception as exc:
            if part.exists():
                try:
                    part.unlink()
                except OSError:
                    pass
            if attempt == retries:
                log(f"[ERR] {rel}: {exc}")
                return (rel, "failed", 0)
            time.sleep(1.5 * attempt)
    return (rel, "failed", 0)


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
    parser.add_argument("--dest", default="data/kg", help="Destination directory (default: data/kg)")
    parser.add_argument("--workers", type=int, default=4, help="Concurrent downloads (default: 4)")
    args = parser.parse_args()

    dest_dir = Path(args.dest)
    dest_dir.mkdir(parents=True, exist_ok=True)

    log(f"Discovering .ttl files under {BASE_URL} ...")
    all_files = discover_ttl_files(BASE_URL)
    selected = filter_by_tier(all_files, args.tier)
    log(f"Found {len(all_files)} total .ttl files; tier '{args.tier}' selected {len(selected)} files.")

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
