"""Cut spectral-line cubes out of public ALMA data around given sources.

For each requested line, ObsCore pointings whose field holds a source (CSV columns name, ra, dec
in degrees) and whose frequency_support covers the line at the given LSR velocity are listed.
Their pipeline cubes (*.cube.I.pbcor.fits) are listed through DataLink and the header of each is
read to find the spectral window with the line; cubes.csv caches that, so a rerun skips it.
ALMA's SODA service then cuts each such cube to a circle around each source and a velocity range
around the line, written as <source>__<cube file>; cutouts.csv lists them.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from pathlib import Path
import re

from alma import archive
from alma.continuum import read_sources
import _http


def pointings(sources, lines, vlsr):
    names, ra, dec = sources
    table = archive.obscore(
        f"data_rights = 'Public' AND dataproduct_type = 'cube' AND {archive.box_clause(ra, dec)}"
    )
    hits = archive.containing(table, names, ra, dec)
    kept = {}
    for row, hit in zip(table, hits):
        wanted = [
            line
            for line in lines
            if archive.in_band(
                row["frequency_support"], archive.observed(archive.LINES[line], vlsr)
            )
        ]
        if hit and wanted:
            key = (str(row["member_ous_uid"]), archive.normalize(row["target_name"]))
            entry = kept.setdefault(
                key,
                {
                    "proposal_id": str(row["proposal_id"]),
                    "sources": set(),
                    "lines": set(),
                },
            )
            entry["sources"].update(hit)
            entry["lines"].update(wanted)
    return kept


def list_cubes(kept, workers):
    mous = sorted({uid for uid, _ in kept})
    with ThreadPoolExecutor(workers) as pool:
        listed = dict(zip(mous, pool.map(archive.products, mous)))
    cubes = []
    for uid, files in listed.items():
        for url, size in files:
            name = url.rsplit("/", 1)[-1]
            key = (uid, archive.target_of(name))
            if name.endswith(archive.CUBE_SUFFIX) and key in kept:
                cubes.append(
                    {
                        "member_ous_uid": uid,
                        "target": key[1],
                        "url": url,
                        "bytes": size,
                        **kept[key],
                    }
                )
    with ThreadPoolExecutor(workers) as pool:
        for cube, (lo, hi, beam) in zip(
            cubes, pool.map(archive.remote_range, [c["url"] for c in cubes])
        ):
            cube.update(lo_ghz=lo, hi_ghz=hi, beam_arcsec=beam)
    return cubes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sources", type=Path, required=True, help="CSV with name, ra, dec"
    )
    parser.add_argument(
        "--line", action="append", choices=sorted(archive.LINES), required=True
    )
    parser.add_argument(
        "--vlsr", type=float, default=0.0, help="source LSR velocity, km/s"
    )
    parser.add_argument(
        "--radius", type=float, default=8.0, help="cutout radius, arcsec"
    )
    parser.add_argument(
        "--half-width", type=float, default=40.0, help="cutout half width, km/s"
    )
    parser.add_argument("--output-dir", type=Path, default=Path("data/alma/lines"))
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    sources = read_sources(args.sources)
    position = {n: (r, d) for n, r, d in zip(*sources)}
    args.output_dir.mkdir(parents=True, exist_ok=True)
    cache = args.output_dir / "cubes.csv"
    fields = [
        "member_ous_uid",
        "proposal_id",
        "target",
        "sources",
        "lines",
        "url",
        "bytes",
        "lo_ghz",
        "hi_ghz",
        "beam_arcsec",
    ]

    if cache.is_file():
        with open(cache, newline="") as stream:
            cubes = list(csv.DictReader(stream))
    else:
        kept = pointings(sources, args.line, args.vlsr)
        print(
            f"{len(kept)} public cube pointings hold a source and a requested line",
            flush=True,
        )
        cubes = list_cubes(kept, args.workers)
        for cube in cubes:
            cube["sources"], cube["lines"] = (
                archive.SEPARATOR.join(sorted(cube["sources"])),
                archive.SEPARATOR.join(sorted(cube["lines"])),
            )
        with open(cache, "w", newline="") as stream:
            writer = csv.DictWriter(stream, fields)
            writer.writeheader()
            writer.writerows(cubes)

    jobs = []
    for cube in cubes:
        lo, hi = float(cube["lo_ghz"]), float(cube["hi_ghz"])
        for line in args.line:
            centre = archive.observed(archive.LINES[line], args.vlsr)
            if not lo <= centre <= hi:
                continue
            for name in cube["sources"].split(archive.SEPARATOR):
                if name not in position:
                    continue
                file = cube["url"].rsplit("/", 1)[-1]
                out = (
                    args.output_dir
                    / f"{re.sub(r'[^A-Za-z0-9.+-]+', '_', name)}__{file}"
                )
                params = archive.cutout_params(
                    file, *position[name], args.radius, centre, args.half_width
                )
                jobs.append(
                    {
                        "source": name,
                        "line": line,
                        "file": file,
                        "beam_arcsec": cube["beam_arcsec"],
                        "cutout": out.name,
                        "params": params,
                        "path": out,
                    }
                )
    print(
        f"{len(jobs)} cutouts from {len({j['file'] for j in jobs})} cubes", flush=True
    )

    def fetch(job):
        try:
            return _http.download(
                archive.SODA, job["path"], params=job["params"], check=archive.is_fits
            )
        except Exception as error:  # a rerun retries what failed
            print(f"{job['cutout']}: {error}", flush=True)
            return -1

    with ThreadPoolExecutor(args.workers) as pool:
        sizes = list(pool.map(fetch, jobs))
    with open(args.output_dir / "cutouts.csv", "w", newline="") as stream:
        writer = csv.DictWriter(
            stream, ["source", "line", "file", "beam_arcsec", "cutout", "bytes"]
        )
        writer.writeheader()
        for job, size in zip(jobs, sizes):
            writer.writerow(
                {k: job[k] for k in ("source", "line", "file", "beam_arcsec", "cutout")}
                | {"bytes": size}
            )
    done = [s for s in sizes if s >= 0]
    print(
        f"{len(done)} of {len(jobs)} cutouts, {sum(done) / 1e9:.2f} GB, in {args.output_dir}"
    )


if __name__ == "__main__":
    main()
