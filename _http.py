"""HTTP helpers for the archive scrapers: retried requests, TAP queries and resumable downloads."""

from http.client import HTTPException
import io
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from astropy.io.votable import parse

USER_AGENT = "skyportal-catalogs"
ATTEMPTS = 5
FITS_END = b"END" + b" " * 77


class TapError(Exception):
    """The TAP service reported an error or a truncated result."""


class TapTruncated(TapError):
    """The result filled MAXREC, so rows may be missing."""


def request(url, params=None, data=None):
    if params:
        url = f"{url}?{urlencode(params)}"
    body = urlencode(data).encode() if data is not None else None
    return Request(url, data=body, headers={"User-Agent": USER_AGENT})


def retried(action, label, attempts=ATTEMPTS, delay=20):
    for attempt in range(attempts):
        try:
            return action()
        except HTTPError as error:
            # Client errors other than rate limiting will not change on a retry.
            if error.code < 500 and error.code != 429 or attempt == attempts - 1:
                raise
            reason = error
        except (HTTPException, URLError, OSError) as error:
            if attempt == attempts - 1:
                raise
            reason = error
        wait = delay * 2**attempt
        print(f"{label}: {reason}; retrying in {wait} s", flush=True)
        time.sleep(wait)


def get(url, params=None, timeout=300):
    def run():
        with urlopen(request(url, params), timeout=timeout) as response:
            return response.read()

    return retried(run, url)


def tap(url, adql, method="GET", maxrec=2_000_000, timeout=1800):
    """Run a synchronous ADQL query and return an astropy Table.

    ALMA's service redirects a POST and drops the query on the way, so it takes GET; MAST's
    takes POST. A result that fills MAXREC is truncated and raises. MAST marks complete results
    OVERFLOW too, so that status alone is not taken as truncation.
    """
    form = {"REQUEST": "doQuery", "LANG": "ADQL", "MAXREC": str(maxrec), "QUERY": adql}

    def run():
        req = request(url, params=form) if method == "GET" else request(url, data=form)
        with urlopen(req, timeout=timeout) as response:
            return response.read()

    votable = parse(io.BytesIO(retried(run, adql[:80])))
    status = [i for r in votable.resources for i in r.infos if i.name == "QUERY_STATUS"]
    error = next((i for i in status if i.value == "ERROR"), None)
    if error is not None:
        raise TapError(f"{(error.content or '')[:300]} ({adql[:200]})")
    table = votable.get_first_table().to_table()
    if len(table) >= maxrec:
        raise TapTruncated(
            f"{len(table)} rows reach MAXREC; narrow the query ({adql[:200]})"
        )
    return table


def fits_header(url, limit=2880 * 20, timeout=300):
    """Read a remote FITS file only as far as the end of its primary header."""

    def run():
        buffer = b""
        with urlopen(request(url), timeout=timeout) as response:
            while len(buffer) < limit:
                block = response.read(2880)
                if not block:
                    break
                buffer += block
                end = buffer.find(FITS_END)
                if end >= 0 and end % 80 == 0:
                    return buffer[: end + 80]
        raise ValueError(
            f"No FITS header end in the first {len(buffer)} bytes of {url}"
        )

    return retried(run, url)


def download(url, path, params=None, timeout=1800, check=None):
    """Fetch url to path through a .part file; an existing path is kept and its size returned.

    check, if given, receives the first bytes of the reply and raises when they are not the
    expected kind of file, so an error page is never saved under the product's name.
    """
    path = Path(path)
    if path.is_file():
        return path.stat().st_size
    partial = path.with_name(path.name + ".part")

    def run():
        size = 0
        with (
            urlopen(request(url, params), timeout=timeout) as response,
            open(partial, "wb") as output,
        ):
            while chunk := response.read(1 << 22):
                if size == 0 and check is not None:
                    check(chunk)
                output.write(chunk)
                size += len(chunk)
        partial.replace(path)
        return size

    try:
        return retried(run, path.name)
    finally:
        partial.unlink(missing_ok=True)
