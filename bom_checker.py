#!/usr/bin/env python3
"""
BOM Checker - Fetches JLCPCB descriptions for parts in a KiCad project.

Reads the project database from the kicad-jlcpcb-tools plugin and fetches
part descriptions from JLCPCB's API. Outputs a CSV that can be reviewed
by AI to verify correct part assignments.
"""

import argparse
import csv
import sqlite3
import sys
import time
from pathlib import Path

import requests


JLCPCB_API_URL = "https://cart.jlcpcb.com/shoppingCart/smtGood/getComponentDetail"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"


def get_parts_from_db(db_path: Path) -> list[dict]:
    """Read parts from project.db, grouped by LCSC number."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    # Get parts that have LCSC numbers and are not excluded from BOM
    cursor.execute("""
        SELECT lcsc, value, footprint, GROUP_CONCAT(reference) as designators
        FROM part_info
        WHERE exclude_from_bom = 0 AND lcsc != '' AND lcsc IS NOT NULL
        GROUP BY lcsc, value
        ORDER BY lcsc
    """)

    parts = []
    for row in cursor.fetchall():
        parts.append({
            "lcsc": row["lcsc"],
            "value": row["value"],
            "footprint": row["footprint"],
            "designators": row["designators"],
        })

    conn.close()
    return parts


def fetch_jlcpcb_details(lcsc: str) -> dict:
    """Fetch part details from JLCPCB API."""
    headers = {"User-Agent": USER_AGENT}
    params = {"componentCode": lcsc}

    try:
        response = requests.get(JLCPCB_API_URL, params=params, headers=headers, timeout=10)
        response.raise_for_status()
        data = response.json()

        if data.get("data"):
            part_data = data["data"]
            return {
                "name": part_data.get("componentName", ""),
                "specs": part_data.get("componentSpecificationEn", ""),
                "description": part_data.get("describe", ""),
                "manufacturer": part_data.get("componentBrandEn", ""),
                "stock": part_data.get("stockCount", 0),
            }
    except requests.RequestException as e:
        print(f"  Warning: Failed to fetch {lcsc}: {e}", file=sys.stderr)
    except (KeyError, ValueError) as e:
        print(f"  Warning: Failed to parse response for {lcsc}: {e}", file=sys.stderr)

    return {"name": "", "specs": "", "description": "", "manufacturer": "", "stock": 0}


def main():
    parser = argparse.ArgumentParser(
        description="Fetch JLCPCB descriptions for parts in a KiCad project BOM"
    )
    parser.add_argument(
        "project_path",
        type=Path,
        help="Path to the KiCad project directory",
    )
    parser.add_argument(
        "-o", "--output",
        type=Path,
        help="Output CSV path (default: <project>/jlcpcb/BOM_with_descriptions.csv)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.5,
        help="Delay between API requests in seconds (default: 0.5)",
    )
    args = parser.parse_args()

    project_path = args.project_path.resolve()
    db_path = project_path / "jlcpcb" / "project.db"

    if not db_path.exists():
        print(f"Error: Project database not found: {db_path}", file=sys.stderr)
        sys.exit(1)

    output_path = args.output or (project_path / "jlcpcb" / "BOM_with_descriptions.csv")

    print(f"Reading parts from: {db_path}")
    parts = get_parts_from_db(db_path)
    print(f"Found {len(parts)} unique part/LCSC combinations")

    print(f"\nFetching JLCPCB descriptions...")
    results = []
    for i, part in enumerate(parts, 1):
        lcsc = part["lcsc"]
        print(f"  [{i}/{len(parts)}] Fetching {lcsc}...")

        details = fetch_jlcpcb_details(lcsc)

        results.append({
            "LCSC": lcsc,
            "Designators": part["designators"],
            "BOM_Value": part["value"],
            "Footprint": part["footprint"],
            "JLCPCB_Name": details["name"],
            "JLCPCB_Specs": details["specs"],
            "JLCPCB_Description": details["description"],
            "Manufacturer": details["manufacturer"],
            "Stock": details["stock"],
        })

        if i < len(parts):
            time.sleep(args.delay)

    print(f"\nWriting output to: {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        fieldnames = [
            "LCSC", "Designators", "BOM_Value", "Footprint",
            "JLCPCB_Name", "JLCPCB_Specs", "JLCPCB_Description",
            "Manufacturer", "Stock"
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results)

    print(f"Done! Wrote {len(results)} parts to {output_path}")


if __name__ == "__main__":
    main()
