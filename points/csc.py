"""Export the Chandra Source Catalog master sources as a SkyPortal points CSV."""

import argparse
import csv
import gzip
import io
from math import isfinite
from pathlib import Path
import sys

from numpy.ma import is_masked

import _http

CATALOG_NAME = "Chandra Source Catalog"
RELEASE = "2.1"
URL = "https://cxc.cfa.harvard.edu/csc/"
TAP = "https://cda.cfa.harvard.edu/csc21tap/sync"
TABLE = "csc21.master_source"
# The service's default output limit; a slice that fills it is split in two.
MAXREC = 100_000
SLICE_DEG = 10
COLUMNS = (
    "name",
    "ra",
    "dec",
    "err_ellipse_r0",
    "err_ellipse_r1",
    "err_ellipse_ang",
    "likelihood_class",
)
CSV_FIELDS = (
    "name",
    "ra",
    "dec",
    "object_type",
    "likelihood_class",
    "err_ellipse_r0_arcsec",
    "err_ellipse_r1_arcsec",
    "err_ellipse_ang_deg",
)
# SkyPortal shows object_type beside each match; "?" marks a candidate, as in SIMBAD.
OBJECT_TYPES = {"TRUE": "X", "MARGINAL": "X?"}


def fetch(tap, start, stop):
    """Master sources with start <= ra < stop, splitting ranges that fill MAXREC."""
    adql = (
        f"SELECT {', '.join(COLUMNS)} FROM {TABLE} "
        f"WHERE ra >= {start!r} AND ra < {stop!r}"
    )
    try:
        return [_http.tap(tap, adql, method="POST", maxrec=MAXREC)]
    except _http.TapTruncated:
        if stop - start < 1e-4:
            raise
        middle = (start + stop) / 2
        return fetch(tap, start, middle) + fetch(tap, middle, stop)


def optional(value):
    return None if is_masked(value) else float(value)


def rows_from(tables):
    rows = []
    for table in tables:
        for item in table:
            name = str(item["name"]).strip()
            ra, dec = optional(item["ra"]), optional(item["dec"])
            if not (
                name
                and ra is not None
                and dec is not None
                and isfinite(ra)
                and isfinite(dec)
                and 0 <= ra < 360
                and -90 <= dec <= 90
            ):
                raise ValueError(f"Invalid name or position for CSC source {name!r}")
            likelihood = str(item["likelihood_class"]).strip()
            if likelihood not in OBJECT_TYPES:
                raise ValueError(f"Unknown likelihood class {likelihood!r} for {name}")
            rows.append(
                {
                    "name": name,
                    "ra": ra,
                    "dec": dec,
                    "object_type": OBJECT_TYPES[likelihood],
                    "likelihood_class": likelihood,
                    "err_ellipse_r0_arcsec": optional(item["err_ellipse_r0"]),
                    "err_ellipse_r1_arcsec": optional(item["err_ellipse_r1"]),
                    "err_ellipse_ang_deg": optional(item["err_ellipse_ang"]),
                }
            )
    rows.sort(key=lambda row: row["name"])
    if len({row["name"] for row in rows}) != len(rows):
        raise ValueError("Duplicate CSC source names")
    return rows


def export(tap=TAP):
    """Every master source, checked against the service's row count."""
    expected = int(_http.tap(tap, f"SELECT COUNT(*) AS n FROM {TABLE}", "POST")[0][0])
    tables = []
    for start in range(0, 360, SLICE_DEG):
        tables += fetch(tap, float(start), float(start + SLICE_DEG))
        print(f"CSC: fetched RA < {start + SLICE_DEG} deg", flush=True)
    rows = rows_from(tables)
    if len(rows) != expected:
        raise ValueError(f"Fetched {len(rows)} CSC sources, the service has {expected}")
    return rows


def write_csv(rows, stream, compress=False):
    """Write rows to a binary stream, gzip-compressed when asked."""
    target = (
        gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=0)
        if compress
        else stream
    )
    text = io.TextIOWrapper(target, encoding="utf-8", newline="")
    writer = csv.DictWriter(text, CSV_FIELDS)
    writer.writeheader()
    writer.writerows(rows)
    text.flush()
    text.detach()
    if compress:
        target.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--tap", default=TAP, help="CSC TAP sync endpoint")
    args = parser.parse_args()
    try:
        rows = export(args.tap)
    except (OSError, ValueError, _http.TapError) as error:
        sys.exit(f"{error}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("wb") as stream:
        write_csv(rows, stream, compress=args.output.suffix == ".gz")
    print(f"Wrote {len(rows):,} CSC {RELEASE} sources to {args.output}")


if __name__ == "__main__":
    main()
