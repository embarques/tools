"""Preserve Tenares appointment coverage IDs through EMSYS's catalog API."""
from __future__ import annotations

from pg2mongo.transfer.progress import progress_items

from collections import Counter
import hashlib
import re

from pg2mongo.employee_import import read_extract, write_report
from pg2mongo.local_catalog import LocalCatalog


# Reviewed initial Tenares map, not a substitute for the live-source extract.
REVIEWED_ROUTES = {
    2: ("MANHATTAN", "MANHATTAN"),
    5: ("BROOKLYN", "BROOKLYN"),
    10: ("BRONX", "BRONX"),
    7: ("QUEENS", "FAR ROCKAWAY, LONG ISLAND CITY, QUEENS"),
    9: ("516", "BALDWIN, BRENTWOOD, CENTRAL ISLIP, COPEY, ELMONT, FREEPORT, HEMPTEAD, HICKSVILLE, HUNTINGTON, LONG BEACH, LONG ISLAND, MELVILLE, VALLEY STREAM, WEST ISLIP, WEST BABILON"),
    3: ("203", "BRIDGEPORT, FAIRFIELD, GREENWICH, NORWALK, STAMFORD, STRATFORD"),
    6: ("WESTCHESTER COUNTY", "MT VERNONT, NEW ROCHELLE, NEW YORK, OSSINIG, PORCHESTER, SLEEPY HOLLOW, TARRY TWOON, TERRY TOW, WECHESTER, WHITE PLAINS, YONKERS, YORK"),
    13: ("973", "ATLANTIC CITY, BAYONNE, BELLE VILLE, BLOOMFIELD, BLOONFIELD, CALDWELL, CARETER, CLIFTON, CLINTON, DOVER, EAST NEWARK, EAST ORANGE, EAST RUTHERFORD, ELIZABETH, GARFIELD, HACKENSAC, HALEDON, HARRISON, HILLSIDE, IRVINGTON, KEARNY, LINDEN, LITTE FERRY, LODY, LYNDHURST, MADISON, MAYWOOD, MONTCLAIR, NEW BRUNSWICK, NEW JERSEY, NEW MILFORD, NEWARK, NORTH ARLINGTON, NORTH PLANFIELD, NUTLEY, ORANGE, PASSAIC, PASSAIC PARK, PATERSON, PERTH AMBOY, PLAINFIELD, RAHWAY, RIDGEFIELD PARK, ROSELLE, ROSELLE PARK, RUTHERFORD, SADDLE BROOK, SOUTH AMBOY, STATEN ISLAND, TOTOWA, TRENTON, UNION, VERONA, WALLINGTON, WAYNE, WEST ORANGE, WOODLAND PARK"),
    4: ("201", "BERGENFIELD, BOGOTA, CLIFFSIDE PARK, DUMONT, EDGEWATER, ELMWOOK PARK, ENGLEWOOD, FAIR LAWN, FAIRFIELD, FAIRVIEW, FORT LEE, GLEN ROCK, GUTTENBERG, HASBROUCK HEIGHT, HAWTHORNE, HOBOKEN, JERSEY CITY, MAYWOOD, MOONACHIE, NEW JERSEY, NORTH BERGEN, PALISADES PARK, PARAMUS, RIDGEFIELD, SECAUCUS, TEANECK, UNION CITY, WEEHAWKEN, WEST NEW YORK"),
}
ZIP = re.compile(r"[0-9]{5}(?:-[0-9]{4})?")
ZIP_RANGE = re.compile(r"([0-9]{5})-([0-9]{5})")


def normalize_content(content):
    if not isinstance(content, str):
        raise ValueError("Coverage must be a comma-separated string")
    entries, seen = [], set()
    for raw in content.split(","):
        value = " ".join(raw.split())
        key = value.casefold()
        if value and key not in seen:
            entries.append(value)
            seen.add(key)
    normalized = ", ".join(entries)
    if not entries or len(entries) > 1000 or len(normalized.encode()) > 65536:
        raise ValueError("Coverage must contain 1–1000 entries and at most 65536 bytes")
    return normalized, entries


def classify(entries):
    cities, zipcodes, ranges = [], [], []
    for value in entries:
        match = ZIP_RANGE.fullmatch(value)
        if match:
            if match[1] > match[2]:
                raise ValueError("ZIP range has inverted bounds")
            ranges.append(value)
        elif ZIP.fullmatch(value):
            zipcodes.append(value)
        else:
            cities.append(value)
    return {"cities": cities, "zipcodes": zipcodes, "zipcodeRanges": ranges}


def city_keys(cities):
    return [city.casefold() for city in cities]


def source_payload(row):
    route_id, name = row.get("id"), row.get("name")
    if type(route_id) is not int or not 1 <= route_id <= 2**32 - 1:
        raise ValueError("Route ID must be a positive uint32")
    if not isinstance(name, str) or not name.strip() or len(name.strip().encode()) > 200:
        raise ValueError("Route name must be nonblank and at most 200 bytes")
    content, entries = normalize_content(row.get("cities"))
    derived = classify(entries)
    if derived["zipcodes"] or derived["zipcodeRanges"]:
        raise ValueError("Initial Tenares route coverage must contain cities only")
    return {"id": route_id, "name": name.strip(), "content": content}


class PredefinedRouteAPI(LocalCatalog):
    resource = "predefined-routes"

    def get(self, route_id):
        status, response = self.request("GET", route_id)
        if status == 404:
            return None
        if status != 200:
            raise ValueError(f"GET predefined route {route_id}: HTTP {status}")
        item = response.get("data") if isinstance(response, dict) else None
        if (not isinstance(item, dict) or type(item.get("id")) is not int
                or item["id"] != route_id or not isinstance(item.get("name"), str)):
            raise ValueError(f"Invalid predefined route response for ID {route_id}")
        content, entries = normalize_content(item.get("content"))
        derived = classify(entries)
        if item["content"] != content or any(item.get(key) != value for key, value in derived.items()):
            raise ValueError(f"Target route {route_id} has inconsistent derived coverage")
        return item


def plan_routes(rows, api, approved_updates=()):
    counts = Counter(row.get("id") for row in rows if type(row.get("id")) is int)
    approved_updates = set(approved_updates)
    report = {"companyId": api.company_id, "source": "/api/pickup/list_routes/",
              "sourceCount": len(rows), "expectedIds": sorted(REVIEWED_ROUTES),
              "rows": [], "errors": []}
    missing = sorted(REVIEWED_ROUTES.keys() - counts.keys())
    if missing:
        report["errors"].append(f"Missing reviewed route IDs: {missing}")
    unreviewed_approvals = approved_updates - REVIEWED_ROUTES.keys()
    if unreviewed_approvals:
        report["errors"].append(f"Update approval contains unreviewed IDs: {sorted(unreviewed_approvals)}")

    for row in progress_items(rows, label="Predefined routes validation"):
        entry = {"id": row.get("id"), "status": "invalid", "errors": []}
        report["rows"].append(entry)
        try:
            payload = source_payload(row)
            route_id = payload["id"]
            entry["payload"] = payload
            if counts[route_id] != 1:
                raise ValueError("Duplicate source route ID")
            reviewed = REVIEWED_ROUTES.get(route_id)
            if (not reviewed or payload["name"] != reviewed[0]
                    or city_keys(payload["content"].split(", ")) != city_keys(reviewed[1].split(", "))):
                raise ValueError("Source route differs from the reviewed Tenares map; reconcile source coverage")
            existing = api.get(route_id)
            if existing is None:
                entry["status"] = "wouldCreate"
                continue
            entry["existing"] = existing
            if existing["name"] != payload["name"]:
                entry["status"] = "collision"
                raise ValueError("Target ID has a different name; reconcile identity manually")
            same_cities = city_keys(existing["cities"]) == city_keys(payload["content"].split(", "))
            has_zip_coverage = bool(existing["zipcodes"] or existing["zipcodeRanges"])
            if same_cities:
                entry["status"] = "preservedZipCoverage" if has_zip_coverage else "unchanged"
            elif has_zip_coverage:
                entry["status"] = "coverageConflict"
                raise ValueError("Target has ZIP coverage; reconcile changed cities in Portal without removing ZIPs")
            elif route_id in approved_updates:
                entry["status"] = "wouldUpdate"
            else:
                entry["status"] = "coverageConflict"
                raise ValueError("Same name but different ordered cities; review identity and use --approve-update ID")
        except ValueError as exc:
            entry["errors"].append(str(exc))
    report["counts"] = dict(Counter(entry["status"] for entry in report["rows"]))
    return report


def import_predefined_routes(api, input_path, report_path, *, dry_run, approved_updates=()):
    content, rows = read_extract(input_path, label="predefined route")
    report = plan_routes(rows, api, approved_updates)
    report.update(sourceSHA256=hashlib.sha256(content).hexdigest(), mode="preview" if dry_run else "apply")

    def save():
        report["counts"] = dict(Counter(entry["status"] for entry in report["rows"]))
        write_report(report_path, report)

    save()
    if report["errors"] or any(entry["errors"] for entry in report["rows"]):
        raise ValueError("Predefined route preview requires reconciliation; see report")
    if dry_run:
        return report

    for entry in progress_items(report["rows"], label="Predefined routes import"):
        if entry["status"] not in {"wouldCreate", "wouldUpdate"}:
            continue  # Exact reruns are read-only; never remove operator ZIP additions.
        route_id = entry["id"]
        try:
            # Recheck the complete previewed state immediately before each write.
            current = api.get(route_id)
            if current != entry.get("existing"):
                raise ValueError(f"Target route {route_id} changed after preview")
            payload = entry["payload"]
            if entry["status"] == "wouldCreate":
                status, _ = api.request("POST", payload=payload)
                expected_status, success = 201, "created"
            else:
                status, _ = api.request("PUT", route_id, {"name": payload["name"], "content": payload["content"]})
                expected_status, success = 200, "updated"
            entry["httpStatus"] = status
            if status != expected_status:
                raise ValueError(f"Route {route_id} write returned HTTP {status}")
            entry["status"] = success
            save()
            saved = api.get(route_id)
            if (saved is None or saved["name"] != payload["name"]
                    or saved["content"] != payload["content"]
                    or saved["zipcodes"] or saved["zipcodeRanges"]):
                raise ValueError(f"Route {route_id} readback mismatch")
            entry["verified"] = True
            save()
        except (ValueError, OSError) as exc:
            entry["errors"].append(str(exc))
            save()
            raise ValueError("Predefined route import stopped; inspect report and rerun the same frozen source") from exc
    return report
