#!/usr/bin/env python3
"""Build a knowledge graph from raw tables, databases, maps, documents and images."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import settings  # noqa: E402
from ingest.build import BuildError, build  # noqa: E402
from ingest.claims import ollama_ask  # noqa: E402
from ingest.vision import Vision  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="Dataset config (.toml); its paths are relative to its folder")
    parser.add_argument("--kg-dir", type=Path, default=settings.kg_data_dir)
    parser.add_argument("--db", type=Path, default=settings.db_path, help="Existing index, used to link names")
    parser.add_argument("--base-url", default=settings.ollama_base_url, help="Ollama, normally the local tunnel port")
    parser.add_argument("--vision-model", default=os.getenv("OLLAMA_VISION_MODEL", ""),
                        help="Reads scans and describes pictures. Empty = skip and list them for review")
    parser.add_argument("--claims-model", default="", help="Proposes relations for a config with [claims]")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1), help="Document parsing processes")
    parser.add_argument("--strict", action="store_true", help="Exit with status 2 when anything needs review")
    args = parser.parse_args()

    vision = Vision(args.base_url, args.vision_model, args.kg_dir.parent / "vision-cache") if args.vision_model else None
    ask = ollama_ask(args.base_url, args.claims_model) if args.claims_model else None
    try:
        report = build(args.config, args.kg_dir, args.db, vision=vision, ask=ask, jobs=args.jobs)
    except KeyError as exc:
        print(f"Build stopped, nothing was changed: missing setting or name {exc}", file=sys.stderr)
        return 1
    except (BuildError, LookupError, ValueError, OSError) as exc:
        print(f"Build stopped, nothing was changed: {exc}", file=sys.stderr)
        return 1
    print(f"Built {report['dataset']}: {report['triples']:,} triples")
    for what, count in report["counts"].items():
        print(f"  {what}: {count:,}")
    if report["review_counts"]:
        print(f"Needs review ({args.kg_dir / 'datasets' / report['dataset'] / 'build.json'}):")
        for code, count in report["review_counts"].items():
            print(f"  {code}: {count:,}")
    return 2 if args.strict and report["review_counts"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
