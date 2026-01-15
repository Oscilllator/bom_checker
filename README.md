# BOM Checker

This script reads a KiCad project's BOM from the kicad-jlcpcb-tools plugin database and fetches the official JLCPCB part descriptions for each LCSC part number. The output CSV can then be reviewed by an AI or manually inspected to verify that the assigned part numbers actually match the intended component values—catching errors like a 500R resistor accidentally assigned to a 5.1k footprint before sending the board to production.

## Usage

```bash
# From a KiCad project directory (reads jlcpcb/project.db)
python bom_checker.py /path/to/kicad/project

# Specify output file
python bom_checker.py /path/to/project -o output.csv

# Adjust number of parallel workers (default 8)
python bom_checker.py /path/to/project --workers 4
```

## Example

See `example.csv` for sample output from a real project.


# Note
Claude wrote all this, I have not so much as opened the source code as of the time of writing.
