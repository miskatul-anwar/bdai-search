"""Standalone photos: time and place from EXIF, a model description, and the area they were taken in."""

from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path
from typing import Any

import shapely
from PIL import ExifTags, Image, ImageOps

from ingest.graph import EV, GEO, KG, XSD, Lit, Review, file_sha256, slug
from ingest.maps import Areas
from ingest.vision import Vision


def _gps(exif: Image.Exif) -> tuple[float, float] | None:
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    try:
        lat, lon = (float(d) + float(m) / 60 + float(s) / 3600 for d, m, s in (gps[2], gps[4]))
        lat, lon = (-lat if gps[1] == "S" else lat), (-lon if gps[3] == "W" else lon)
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None
    # Cameras without a fix write 0, 0. NaN fails the range test.
    return (lat, lon) if abs(lat) <= 90 and abs(lon) <= 180 and (lat, lon) != (0, 0) else None


def _taken(exif: Image.Exif) -> str | None:
    raw = exif.get_ifd(ExifTags.IFD.Exif).get(ExifTags.Base.DateTimeOriginal)
    try:
        return datetime.strptime(str(raw).strip("\x00 "), "%Y:%m:%d %H:%M:%S").isoformat() if raw else None
    except ValueError:
        return None


def add_image(kg: KG, path: Path, rel: str, spec: dict[str, Any], areas: Areas, vision: Vision | None, review: Review) -> None:
    with Image.open(path) as image:
        exif = image.getexif()
        gps, taken = _gps(exif), _taken(exif)
        description = ""
        if vision:
            shown = ImageOps.exif_transpose(image).convert("RGB")
            shown.thumbnail((1600, 1600))
            buffer = io.BytesIO()
            shown.save(buffer, "PNG")
            description = vision.describe(buffer.getvalue())
    # The KG is public, so exact positions are only written when the config asks for them.
    location = spec.get("location", "area")
    pairs: list[tuple[str, str | Lit | None]] = [
        (EV + "description", Lit(description) if description else None),
        (EV + "extractionMethod", Lit(f"vision model {vision.model}") if vision and description else None),
        (EV + "takenAt", Lit(taken, XSD + "dateTime") if taken else None),
    ]
    if gps and location != "none":
        inside = areas.containing(shapely.Point(gps[1], gps[0]))
        pairs += [(GEO + "sfWithin", area) for area in inside]
        if not inside:
            review.add("no_area", rel, "The photo's position is outside every boundary layer")
        if location == "exact":
            pairs += [(EV + "latitude", Lit(f"{gps[0]:.6f}", XSD + "decimal")),
                      (EV + "longitude", Lit(f"{gps[1]:.6f}", XSD + "decimal"))]
    elif not gps:
        review.add("no_position", rel, "The photo has no GPS position")
    pairs += [(EV + "fileName", Lit(rel)), (EV + "sha256", Lit(file_sha256(path)))]
    kg.entity("abox/photos.ttl", kg.abox("photos", slug(rel)), EV + "Photo", path.stem.replace("_", " "), *pairs)
