"""ALMA science archive access: ObsCore queries, DataLink product lists and SODA cutouts.

Every request to an ALMA mirror goes through mirrored(), which moves on to the next mirror
when one is down and starts later requests from the mirror that last answered.
"""

from http.client import HTTPException
import io
import re
import threading
from urllib.error import HTTPError, URLError

import numpy as np
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.io.votable import parse, parse_single_table

import _http

# NRAO goes last: when it is offline its connections hang through every retry.
MIRRORS = [
    "https://almascience.eso.org",
    "https://almascience.nao.ac.jp",
    "https://almascience.nrao.edu",
]
TAP = f"{MIRRORS[0]}/tap/sync"
DATALINK = f"{MIRRORS[0]}/datalink/sync"
SODA = f"{MIRRORS[0]}/soda/sync"
_mirror_lock = threading.Lock()
C_KMS = 299792.458
# Rest frequencies in GHz (CDMS).
LINES = {
    "12CO 1-0": 115.2712018,
    "12CO 2-1": 230.5380000,
    "12CO 3-2": 345.7959899,
    "13CO 2-1": 220.3986842,
    "C18O 2-1": 219.5603541,
}
POINTING_COLUMNS = (
    "member_ous_uid, proposal_id, target_name, s_ra, s_dec, s_fov, dataproduct_type, "
    "frequency_support, spatial_resolution, data_rights"
)
CONTINUUM_SUFFIXES = (".cont.I.tt0.pbcor.fits", ".cont.I.pbcor.fits")
CUBE_SUFFIX = ".cube.I.pbcor.fits"


def unavailable(error):
    """Whether an error says the mirror is down, as opposed to the request being wrong."""
    if isinstance(error, HTTPError):
        return error.code == 404 or error.code >= 500
    return isinstance(error, (URLError, HTTPException, OSError))


def mirrored(action, url):
    """action(url) on each ALMA mirror in turn, starting from the one that last answered.

    A 404, a server error or a failed connection moves on to the next mirror; any other
    error is raised. A URL on another host goes to action as given.
    """
    with _mirror_lock:
        order = list(MIRRORS)
    head = next((m for m in order if url.startswith(m + "/")), None)
    if head is None:
        return action(url)
    path = url[len(head) :]
    for i, mirror in enumerate(order):
        try:
            result = action(mirror + path)
        except Exception as error:
            if not unavailable(error) or i == len(order) - 1:
                raise
            print(f"{mirror} unavailable ({error}); trying {order[i + 1]}", flush=True)
            continue
        if i:
            with _mirror_lock:
                MIRRORS.remove(mirror)
                MIRRORS.insert(0, mirror)
        return result


def get(url, params=None):
    return mirrored(lambda u: _http.get(u, params), url)


def download(url, path, **kwargs):
    return mirrored(lambda u: _http.download(u, path, **kwargs), url)


def obscore(where, columns=POINTING_COLUMNS):
    adql = f"SELECT {columns} FROM ivoa.obscore WHERE {where}"
    return mirrored(lambda u: _http.tap(u, adql), TAP)


def box_clause(ra, dec, pad=0.1):
    """An ObsCore WHERE clause for pointing centres near the given positions (no RA wrap)."""
    return (
        f"s_ra BETWEEN {np.min(ra) - pad} AND {np.max(ra) + pad} "
        f"AND s_dec BETWEEN {np.min(dec) - pad} AND {np.max(dec) + pad}"
    )


SEPARATOR = "; "


def containing(pointings, names, ra, dec):
    """For each pointing, the sorted names of the sources inside its field of view."""
    centres = SkyCoord(
        np.asarray(pointings["s_ra"], float),
        np.asarray(pointings["s_dec"], float),
        unit="deg",
    )
    src, pnt, sep, _ = centres.search_around_sky(
        SkyCoord(ra, dec, unit="deg"), 3 * u.arcmin
    )
    inside = sep.deg < np.asarray(pointings["s_fov"], float)[pnt] / 2
    hits = [set() for _ in range(len(pointings))]
    for s, p in zip(src[inside], pnt[inside]):
        hits[p].add(names[s])
    return [sorted(h) for h in hits]


def normalize(target):
    return re.sub(r"[^A-Za-z0-9]+", "_", str(target)).strip("_")


def target_of(name):
    """The science target of a pipeline product file name, normalized; None for calibrators."""
    match = re.match(r"member\.uid___[^.]+\.(.+?)_sci\.spw", name)
    return normalize(match.group(1)) if match else None


def products(member_ous_uid):
    """Every product file of a member OUS as (access URL, bytes), with -1 for unknown sizes.

    DataLink answers for the MOUS with one service descriptor per product tarball; each of
    those lists the files inside it.
    """
    top = parse(io.BytesIO(get(DATALINK, {"ID": member_ous_uid})))
    files = []
    for resource in top.resources:
        if resource.type != "meta":
            continue
        url = next((p.value for p in resource.params if p.name == "accessURL"), "")
        if "_of_" not in str(url):
            continue
        table = parse_single_table(io.BytesIO(get(url))).to_table()
        sizes = np.ma.filled(np.ma.asarray(table["content_length"], dtype=float), -1)
        files += [(str(a), int(n)) for a, n in zip(table["access_url"], sizes)]
    return files


def spectral_range(header):
    """(lowest, highest) frequency in GHz and the beam major axis in arcsec of an image header."""
    axis = next(
        i
        for i in range(1, header["NAXIS"] + 1)
        if "FREQ" in str(header.get(f"CTYPE{i}", ""))
    )
    ends = header[f"CRVAL{axis}"] + header[f"CDELT{axis}"] * (
        np.array([1, header[f"NAXIS{axis}"]]) - header[f"CRPIX{axis}"]
    )
    lo, hi = sorted(ends / 1e9)
    return lo, hi, header.get("BMAJ", np.nan) * 3600


def remote_range(url):
    return spectral_range(
        fits.Header.fromstring(
            mirrored(_http.fits_header, url).decode("ascii", "replace")
        )
    )


def observed(line_ghz, vlsr):
    return line_ghz * (1 - vlsr / C_KMS)


def in_band(support, frequency_ghz):
    """Whether an ObsCore frequency_support string has a window holding the frequency."""
    for lo, hi in re.findall(r"\[(\d+\.?\d*)\.\.(\d+\.?\d*)GHz", str(support)):
        if float(lo) <= frequency_ghz <= float(hi):
            return True
    return False


def cutout_params(
    file_name, ra, dec, radius_arcsec, centre_ghz=None, half_width_kms=None
):
    """SODA parameters for a circle around (ra, dec) and, for a cube, a band around a frequency."""
    params = {"ID": file_name, "CIRCLE": f"{ra} {dec} {radius_arcsec / 3600}"}
    if centre_ghz is not None:
        edges = centre_ghz * 1e9 * (1 + np.array([1, -1]) * half_width_kms / C_KMS)
        lo, hi = sorted(2.99792458e8 / edges)
        params["BAND"] = f"{lo} {hi}"
    return params


def is_fits(first_bytes):
    if not first_bytes.startswith(b"SIMPLE"):
        raise ValueError(f"Expected FITS, got: {first_bytes[:200]!r}")
