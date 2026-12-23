"""Shapefile, GeoJSON, GeoPackage and KML layers to entities, plus 'which area contains this?'."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pyogrio
import shapely
from pyproj import CRS, Geod, Transformer

from ingest.graph import DCT, EV, GEO, KG, XSD, Lit, Review, camel, lower_camel, slug
from ingest.resolve import Resolver

WGS84 = CRS.from_user_input("OGC:CRS84")  # longitude, latitude: the GeoSPARQL default
_GEOD = Geod(ellps="WGS84")


class Areas:
    """Boundary polygons from every layer marked `boundary = true`."""

    def __init__(self) -> None:
        self._items: list[tuple[str, str, Any]] = []
        self._tree: shapely.STRtree | None = None

    def add(self, iri: str, layer: str, geometry: Any) -> None:
        self._items.append((iri, layer, geometry))
        self._tree = None

    def containing(self, point: Any, skip_layer: str | None = None) -> list[str]:
        if not self._items:
            return []
        if self._tree is None:
            self._tree = shapely.STRtree([g for _, _, g in self._items])
        hits = self._tree.query(point, predicate="covered_by")
        return [self._items[i][0] for i in sorted(hits) if self._items[i][1] != skip_layer]


def _plain(value: Any) -> str:
    if value is None or value != value:  # NaN is not equal to itself
        return ""
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def build_map(
    kg: KG, spec: dict[str, Any], root: Path, resolver: Resolver, review: Review, areas: Areas, source_iri: str
) -> list[tuple[str, str, Any]]:
    """Add one layer. Returns (iri, layer, point) so the caller can place features inside areas."""
    path, source = root / spec["path"], spec["name"]
    meta, _, blobs, columns = pyogrio.raw.read(path, layer=spec.get("layer"))
    crs = spec.get("crs") or meta["crs"]
    if not crs:
        review.add("no_coordinate_system", source,
                   "Layer left out: it has no coordinate system (a shapefile needs its .prj). Set 'crs' if you know it.")
        return []
    crs = CRS.from_user_input(crs)
    project = None if crs == WGS84 else Transformer.from_crs(crs, WGS84, always_xy=True).transform
    fields = dict(zip(meta["fields"], columns))
    links = spec.get("links", {})
    wanted = [spec["label"], *([spec["key"]] if "key" in spec else []), *spec.get("properties", {}), *links]
    if missing := [c for c in wanted if c not in fields]:
        raise ValueError(f"{source}: no field {missing}. Found {sorted(fields)}")

    name = camel(spec["class"])
    layer = camel(source)
    cls = kg.define_class(name, spec["class"])
    props = {c: kg.define_property(lower_camel(p), p) for c, p in spec.get("properties", {}).items()}
    link_props = {
        c: (kg.define_property(lower_camel(cfg["property"]), cfg["property"], link=True),
            resolver.members(cfg["members"], cfg.get("aliases")))
        for c, cfg in links.items()
    }
    placed: list[tuple[str, str, Any]] = []
    seen: set[str] = set()
    for i, blob in enumerate(blobs):
        geometry = shapely.from_wkb(blob) if blob is not None else None
        if geometry is None or geometry.is_empty:
            review.add("empty_geometry", source, "Feature left out: no geometry", row=i)
            continue
        if not geometry.is_valid:
            geometry = shapely.make_valid(geometry)
            review.add("repaired_geometry", source, "Invalid geometry was repaired; check it", row=i)
        geometry = shapely.force_2d(geometry)
        if project:
            geometry = shapely.transform(geometry, project, interleaved=False)
        west, south, east, north = geometry.bounds
        if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
            review.add("outside_the_earth", source, "Feature left out: the coordinate system looks wrong", row=i,
                       bounds=[west, south, east, north])
            continue
        key = _plain(fields[spec["key"]][i]) if "key" in spec else str(i)
        if not key or key in seen:
            review.add("duplicate_key", source, f"Feature left out: key '{key}' is empty or repeats", row=i)
            continue
        seen.add(key)
        iri = kg.abox(layer, slug(key))
        point = geometry.representative_point()
        shape = shapely.set_precision(shapely.simplify(geometry, spec.get("simplify", 0.001)), 1e-5)
        shape = point if shape.is_empty else shape
        pairs: list[tuple[str, str | Lit | None]] = [
            (DCT + "identifier", Lit(key)),
            (DCT + "source", source_iri),
            (EV + "latitude", Lit(f"{point.y:.5f}", XSD + "decimal")),
            (EV + "longitude", Lit(f"{point.x:.5f}", XSD + "decimal")),
        ]
        if geometry.area:
            km2 = abs(_GEOD.geometry_area_perimeter(geometry)[0]) / 1e6
            pairs.append((EV + "areaKm2", Lit(f"{km2:.4f}", XSD + "decimal")))
        pairs += [(p, Lit(_plain(fields[c][i]))) for c, p in props.items() if _plain(fields[c][i])]
        for column, (prop, members) in link_props.items():
            value = _plain(fields[column][i])
            match = members.match(value) if value else None
            if match and match.iri:
                pairs.append((prop, match.iri))
            elif match:
                review.add("unmatched_name", source, f"'{value}' {match.reason} in {members.path}",
                           row=i, column=column, suggestions=match.suggestions)
        # Last, so that names and values come first in search snippets.
        pairs.append((GEO + "asWKT", Lit(shape.wkt, GEO + "wktLiteral")))
        kg.entity(f"abox/{layer}.ttl", iri, cls, _plain(fields[spec["label"]][i]) or f"{spec['class']} {key}", *pairs)
        placed.append((iri, source, point))
        if spec.get("boundary"):
            areas.add(iri, source, geometry)
    return placed
