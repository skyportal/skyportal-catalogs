"""Download, prepare, and upload a catalog to a SkyPortal instance."""

import argparse
import gzip
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

import _http
from _catalog_upload import CatalogUpload, file_manifest
from galaxy import ned_lvs, regalade
from galaxy._fits import write_catalog
from points import csc
from simbad import export as simbad_export

REGALADE_URL = (
    "https://drive.usercontent.google.com/download"
    "?id=1Qsh9HEYLd3YCVaKVRW4OfOsLpnvuYEgy&export=download&confirm=t"
)
NED_LVS_URL = "https://ned.ipac.caltech.edu/NED::LVS/fits/Current/"
GALAXIES = {
    "regalade": ("REGALADE", REGALADE_URL, regalade.map_chunk),
    "ned-lvs": ("NEDLVS", NED_LVS_URL, ned_lvs.map_chunk),
}
PREPARATION_VERSION = 1
BUFFER_SIZE = 4 * 1024 * 1024


def cache_key(*parts):
    return hashlib.sha256(repr(parts).encode()).hexdigest()[:24]


def cache_write(destination, write):
    if destination.is_file():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
            temporary = Path(stream.name)
            write(stream)
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def local_input(source, cache_dir, label):
    parsed = urlsplit(source)
    if not parsed.scheme:
        path = Path(source).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"Input file not found: {path}")
        return path
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Catalog URLs must use HTTPS without embedded credentials")

    destination = cache_dir / f"{label}-{cache_key(source)}.download"

    def download(stream):
        print(f"Downloading {label}", flush=True)
        with urlopen(source, timeout=90) as response:
            if urlsplit(response.url).scheme != "https":
                raise ValueError("Catalog download redirected to a non-HTTPS URL")
            if response.status != 200:
                raise ValueError(
                    f"Expected the complete file for {label}, got HTTP {response.status}"
                )
            if response.headers.get_content_type() == "text/html":
                raise ValueError(f"Expected a catalog file for {label}, received HTML")
            expected = response.headers.get("Content-Length")
            copyfileobj(response, stream, BUFFER_SIZE)
            if expected is not None and stream.tell() != int(expected):
                raise ValueError(f"Incomplete download for {label}")
            if stream.tell() == 0:
                raise ValueError(f"Empty download for {label}")

    cache_write(destination, download)
    return destination


def input_key(path):
    stat = path.stat()
    return cache_key(
        path.resolve(), stat.st_size, stat.st_mtime_ns, PREPARATION_VERSION
    )


def prepare_galaxy(args):
    catalog, default_source, map_chunk = GALAXIES[args.kind]
    source = local_input(args.catalog_fits or default_source, args.cache_dir, args.kind)
    output = args.cache_dir / f"{args.kind}-{input_key(source)}.csv.gz"
    if not output.is_file():
        print(f"Preparing {catalog} CSV", flush=True)
        count = write_catalog(source, output, map_chunk, 100_000, compress=True)
        print(f"Prepared {count:,} {catalog} galaxies", flush=True)
    return {"kind": "galaxy", "catalog_name": args.catalog_name or catalog}, {
        "galaxies": output
    }


def prepare_snapshot_file(source, cache_dir, label):
    source = local_input(source, cache_dir, label)
    with source.open("rb") as stream:
        if stream.read(2) == b"\x1f\x8b":
            return source
    destination = cache_dir / f"{label}-{input_key(source)}.csv.gz"

    def compress(stream):
        with (
            source.open("rb") as raw,
            gzip.GzipFile(
                filename="", mode="wb", fileobj=stream, compresslevel=1, mtime=0
            ) as zipped,
        ):
            copyfileobj(raw, zipped, BUFFER_SIZE)

    cache_write(destination, compress)
    return destination


def prepare_simbad(args):
    if args.basic is None and args.ident is None:
        release, basic, ident = simbad_export.export(
            args.tap, args.cache_dir / f"simbad-{cache_key(args.tap)}"
        )
        args.release = args.release or release
        args.basic, args.ident = str(basic), str(ident)
    elif args.basic is None or args.ident is None or not args.release:
        raise ValueError("Pass --release, --basic, and --ident together")
    label = {"kind": "simbad", "release": args.release}
    files = {
        name: prepare_snapshot_file(
            getattr(args, name), args.cache_dir, f"simbad-{name}"
        )
        for name in ("basic", "ident")
    }
    return label, files


def prepare_csc(args):
    if args.points:
        source = prepare_snapshot_file(args.points, args.cache_dir, "csc")
    else:
        source = args.cache_dir / f"csc-{csc.RELEASE}-{cache_key(args.tap)}.csv.gz"
        cache_write(
            source, lambda stream: csc.write_csv(csc.export(args.tap), stream, True)
        )
    label = {
        "kind": "points",
        "catalog_name": csc.CATALOG_NAME,
        "release": csc.RELEASE,
        "url": csc.URL,
    }
    return label, {"points": source}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="kind", required=True)
    for name in (*GALAXIES, "simbad", "csc"):
        command = commands.add_parser(name)
        command.add_argument("--base-url", required=True)
        command.add_argument("--cache-dir", type=Path, default=Path("data/uploads"))
        command.add_argument("--group-id", type=int, action="append", dest="group_ids")
        if name in GALAXIES:
            command.add_argument(
                "--catalog-fits", help="Use a local FITS file or a custom HTTPS URL"
            )
            command.add_argument(
                "--catalog-name", help="Override the SkyPortal catalog name"
            )
        elif name == "csc":
            command.add_argument(
                "--points", help="Prepared CSC points CSV path or HTTPS URL"
            )
            command.add_argument(
                "--tap", default=csc.TAP, help="CSC TAP sync endpoint to export from"
            )
        else:
            command.add_argument(
                "--release",
                help="Release label; defaults to the exported snapshot's update date",
            )
            command.add_argument(
                "--tap",
                default=simbad_export.CDS_TAP,
                help="SIMBAD TAP service or mirror to export from",
            )
            command.add_argument(
                "--basic", help="Matched basic CSV path or HTTPS URL"
            )
            command.add_argument(
                "--ident", help="Matched ident CSV path or HTTPS URL"
            )

    args = parser.parse_args()
    token = os.environ.get("SKYPORTAL_TOKEN")
    if not token:
        parser.error("Set SKYPORTAL_TOKEN for authenticated API calls")
    if args.group_ids and any(group <= 0 for group in args.group_ids):
        parser.error("--group-id must be a positive integer")
    try:
        portal = CatalogUpload(args.base_url, token)
        if args.kind in GALAXIES:
            manifest, files = prepare_galaxy(args)
        elif args.kind == "csc":
            manifest, files = prepare_csc(args)
        else:
            manifest, files = prepare_simbad(args)
        if args.group_ids:
            manifest["group_ids"] = sorted(set(args.group_ids))
        manifest["files"] = {
            name: file_manifest(path, "gzip") for name, path in files.items()
        }
        result = portal.upload(manifest, files)
        print(json.dumps(result, indent=2, sort_keys=True))
    except (
        OSError,
        URLError,
        HTTPException,
        ValueError,
        KeyError,
        simbad_export.TapError,
        _http.TapError,
    ) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
