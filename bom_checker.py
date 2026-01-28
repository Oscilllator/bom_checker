#!/usr/bin/env python3
"""
BOM Checker - Fetches JLCPCB descriptions for parts in a KiCad project.

Reads the project database from the kicad-jlcpcb-tools plugin and fetches
part descriptions from JLCPCB's API. Outputs a CSV that can be reviewed
by AI to verify correct part assignments.
"""

import argparse
import csv
import re
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests


def get_lcsc_from_schematics(project_path: Path) -> dict[str, str]:
    """Extract LCSC Part fields from KiCad schematic files.

    Returns a dict mapping reference designator to LCSC part number.
    """
    lcsc_map = {}

    # Find all schematic files
    schematic_files = list(project_path.glob("*.kicad_sch"))

    for sch_file in schematic_files:
        content = sch_file.read_text(encoding="utf-8")

        # KiCad 6+ schematic format has symbol instances with:
        # - (property "LCSC Part" "C12345" ...) for the LCSC number
        # - (instances (project "" (path "..." (reference "R1") ...))) for the designator

        # Find symbol blocks - they start with (symbol followed by newline and (lib_id
        # and end before the next top-level (symbol or end of symbols section
        # We use a simpler approach: find each top-level symbol block

        # Split by top-level symbol declarations (outside lib_symbols)
        # First, find where lib_symbols ends
        lib_symbols_end = content.find("\n\t(symbol")
        if lib_symbols_end == -1:
            continue

        # Get only the part after lib_symbols
        instances_section = content[lib_symbols_end:]

        # Find all symbol blocks with their content
        # Each symbol block starts with \n\t(symbol and contains properties and instances
        symbol_blocks = re.split(r'\n\t\(symbol\b', instances_section)

        for block in symbol_blocks[1:]:  # Skip first empty split
            # Extract LCSC Part field (try common variations)
            lcsc_match = re.search(
                r'\(property\s+"(?:LCSC Part|LCSC|JLCPCB Part|JLC Part)"\s+"([^"]*)"',
                block,
                re.IGNORECASE
            )

            # Extract reference from instances section
            ref_match = re.search(
                r'\(instances\s+\(project\s+"[^"]*"\s+\(path\s+"[^"]*"\s+\(reference\s+"([^"]+)"',
                block
            )

            if ref_match:
                reference = ref_match.group(1)
                # Skip power symbols
                if reference.startswith("#"):
                    continue

                if lcsc_match:
                    lcsc_map[reference] = lcsc_match.group(1)
                else:
                    lcsc_map[reference] = ""

    return lcsc_map


def extract_value(description: str) -> str:
    """Extract the primary electrical value from a JLCPCB description."""
    if not description:
        return ""

    # Inductance: look for values like 6.8nH, 10uH (check before resistance due to mΩ conflicts)
    match = re.search(r'(\d+(?:\.\d+)?[pnuμm]?H)\b', description)
    if match:
        return match.group(1)

    # Capacitance: look for values like 100nF, 22uF, 470pF
    match = re.search(r'(\d+(?:\.\d+)?[pnuμm]?F)', description)
    if match:
        return match.group(1)

    # Resistance: look for values like 10kΩ, 470Ω, 4.7MΩ
    match = re.search(r'(\d+(?:\.\d+)?[kKmM]?Ω)', description)
    if match:
        return match.group(1)

    return ""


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
        help="Path to KiCad project directory",
    )
    parser.add_argument(
        "-o", "--output",
        type=Path,
        help="Output CSV path (default: <project>/jlcpcb/BOM_with_descriptions.csv)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=8,
        help="Number of parallel workers for API requests (default: 8)",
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

    print("Reading LCSC fields from schematic files...")
    schematic_lcsc = get_lcsc_from_schematics(project_path)
    print(f"Found {sum(1 for v in schematic_lcsc.values() if v)} LCSC fields in schematics")

    print(f"\nFetching JLCPCB descriptions with {args.workers} workers...")

    def fetch_part(part):
        details = fetch_jlcpcb_details(part["lcsc"])

        # Get schematic LCSC values for all designators in this group
        designators = part["designators"].split(",")
        sch_lcsc_values = set()
        for des in designators:
            des = des.strip()
            if des in schematic_lcsc and schematic_lcsc[des]:
                sch_lcsc_values.add(schematic_lcsc[des])

        # Join unique schematic LCSC values (usually should be just one)
        sch_lcsc_str = ",".join(sorted(sch_lcsc_values)) if sch_lcsc_values else ""

        return {
            "LCSC": part["lcsc"],
            "Schematic_LCSC": sch_lcsc_str,
            "Designators": part["designators"],
            "Schematic_Value": part["value"],
            "JLCPCB_Value": extract_value(details["description"]),
            "Footprint": part["footprint"],
            "JLCPCB_Name": details["name"],
            "JLCPCB_Description": details["description"],
            "Manufacturer": details["manufacturer"],
            "Stock": details["stock"],
        }

    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {executor.submit(fetch_part, part): part for part in parts}
        for i, future in enumerate(as_completed(futures), 1):
            part = futures[future]
            print(f"  [{i}/{len(parts)}] Fetched {part['lcsc']}")
            results.append(future.result())

    # Sort results by LCSC to maintain consistent ordering
    results.sort(key=lambda x: x["LCSC"])

    print(f"\nWriting output to: {output_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        fieldnames = [
            "LCSC", "Schematic_LCSC", "Designators", "Schematic_Value", "JLCPCB_Value",
            "Footprint", "JLCPCB_Name", "JLCPCB_Description", "Manufacturer", "Stock"
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results)

    print(f"Done! Wrote {len(results)} parts to {output_path}")


if __name__ == "__main__":
    main()
