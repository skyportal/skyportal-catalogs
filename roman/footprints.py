"""Roman WFI L2 detector footprints from MAST, and which positions land on a detector.

    python -m roman.footprints --output data/roman/l2_footprints.ecsv

The CAOM ObsPointing table is queried in windows of observation start time so no answer
reaches the service's row cap. Dark, grism and prism exposures are left out.
"""

import argparse
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.table import Table, vstack
from astropy.time import Time

import _http

TAP = "https://mast.stsci.edu/vo-tap/api/v0.1/caom/sync"
FIRST_MJD = 61290.0
WINDOW_DAYS = 5.0
# A WFI detector is about 7.5 arcmin on a side, so its centre is within this of any point on it.
DETECTOR_REACH = 0.09 * u.deg


def fetch(start_mjd=FIRST_MJD, stop_mjd=None, window=WINDOW_DAYS):
    stop_mjd = stop_mjd or Time(datetime.now(timezone.utc)).mjd + 1
    parts = []
    for start in np.arange(start_mjd, stop_mjd, window):
        table = _http.tap(
            TAP,
            "SELECT proposal_id, obs_id, filters, t_min, s_ra, s_dec, s_region FROM dbo.ObsPointing "
            "WHERE obs_collection = 'ROMAN' AND calib_level = 2 "
            "AND filters NOT IN ('DARK', 'GRISM', 'PRISM') "
            f"AND t_min >= {start} AND t_min < {start + window}",
            method="POST",
            maxrec=500_000,
        )
        if len(table):
            for column in ("proposal_id", "obs_id", "filters", "s_region"):
                table[column] = [str(v) for v in table[column]]
            parts.append(table)
    return vstack(parts)


def load(path="data/roman/l2_footprints.ecsv"):
    return Table.read(path)


def polygon(region):
    """Vertices of an STC-S POLYGON as an (n, 2) array of RA, Dec in degrees."""
    numbers = []
    for word in str(region).split()[1:]:
        try:
            numbers.append(float(word))
        except ValueError:
            pass
    return np.array(numbers).reshape(-1, 2)


def contains(vertices, ra, dec):
    """Even-odd test on a tangent plane at the first vertex, so polygons across RA 0 work."""
    ra0, dec0 = vertices[0]
    scale = np.cos(np.radians(dec0))
    x = ((vertices[:, 0] - ra0 + 180) % 360 - 180) * scale
    y = vertices[:, 1]
    px = ((np.asarray(ra, float) - ra0 + 180) % 360 - 180) * scale
    py = np.asarray(dec, float)
    inside = np.zeros(np.shape(px), bool)
    for i in range(len(x)):
        j = i - 1
        crosses = (y[i] > py) != (y[j] > py)
        with np.errstate(divide="ignore", invalid="ignore"):
            at = x[i] + (py - y[i]) * (x[j] - x[i]) / (y[j] - y[i])
        inside ^= crosses & (px < at)
    return inside


def on_detector(ra, dec, footprints, programs=None):
    """Whether each position falls on a detector of the footprints (optionally some programs)."""
    ra, dec = np.atleast_1d(ra).astype(float), np.atleast_1d(dec).astype(float)
    if programs is not None:
        keep = np.isin(
            [str(p) for p in footprints["proposal_id"]], [str(p) for p in programs]
        )
        footprints = footprints[keep]
    hit = np.zeros(len(ra), bool)
    if not len(footprints) or not len(ra):
        return hit
    centres = SkyCoord(
        np.asarray(footprints["s_ra"], float),
        np.asarray(footprints["s_dec"], float),
        unit="deg",
    )
    point, detector, _, _ = centres.search_around_sky(
        SkyCoord(ra, dec, unit="deg"), DETECTOR_REACH
    )
    for d in np.unique(detector):
        todo = point[(detector == d) & ~hit[point]]
        if len(todo):
            hit[todo] |= contains(
                polygon(footprints["s_region"][d]), ra[todo], dec[todo]
            )
    return hit


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--output", type=Path, default=Path("data/roman/l2_footprints.ecsv")
    )
    parser.add_argument("--start-mjd", type=float, default=FIRST_MJD)
    parser.add_argument("--stop-mjd", type=float)
    args = parser.parse_args()
    table = fetch(args.start_mjd, args.stop_mjd)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    table.write(args.output, overwrite=True)
    programs = sorted(set(table["proposal_id"]))
    print(
        f"{len(table)} L2 detector footprints from {len(programs)} programs in {args.output}"
    )


if __name__ == "__main__":
    main()
