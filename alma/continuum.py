"""Download the ALMA pipeline continuum images of public pointings that contain given sources.

Pointings come from ObsCore, either near the sources or in one project. With a sources CSV
(columns name, ra, dec in degrees) only pointings whose field of view holds a source are kept.
Each kept pointing's aggregate continuum image (*.cont.I.tt0.pbcor.fits, else *.cont.I.pbcor.fits)
is fetched; the pipeline does not image every pointing, and continuum.csv says which have one.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from pathlib import Path

from alma import archive
import _http


def read_sources(path):
    with open(path, newline="") as stream:
        rows = list(csv.DictReader(stream))
    return (
        [r["name"] for r in rows],
        [float(r["ra"]) for r in rows],
        [float(r["dec"]) for r in rows],
    )


def pointings(project=None, sources=None):
    where = ["data_rights = 'Public'"]
    if project:
        where.append(f"proposal_id = '{project}'")
    if sources:
        where.append(archive.box_clause(sources[1], sources[2]))
    table = archive.obscore(" AND ".join(where))
    rows = {}
    hits = archive.containing(table, *sources) if sources else [[]] * len(table)
    for row, hit in zip(table, hits):
        key = (str(row["member_ous_uid"]), archive.normalize(row["target_name"]))
        if sources and not hit:
            continue
        rows[key] = {
            "member_ous_uid": key[0],
            "proposal_id": str(row["proposal_id"]),
            "target": key[1],
            "ra": float(row["s_ra"]),
            "dec": float(row["s_dec"]),
            "sources": archive.SEPARATOR.join(hit),
        }
    return rows


def continuum_files(member_ous_uid):
    by_target = {}
    for url, size in archive.products(member_ous_uid):
        name = url.rsplit("/", 1)[-1]
        target = archive.target_of(name)
        for rank, suffix in enumerate(archive.CONTINUUM_SUFFIXES):
            if (
                target
                and name.endswith(suffix)
                and rank < by_target.get(target, (99,))[0]
            ):
                by_target[target] = (rank, url, size)
    return {t: (url, size) for t, (_, url, size) in by_target.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", help="ALMA project code, e.g. 2019.1.01813.S")
    parser.add_argument("--sources", type=Path, help="CSV with name, ra, dec")
    parser.add_argument("--output-dir", type=Path, default=Path("data/alma/continuum"))
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    if not args.project and not args.sources:
        parser.error("give --project, --sources or both")
    sources = read_sources(args.sources) if args.sources else None
    args.output_dir.mkdir(parents=True, exist_ok=True)

    kept = pointings(args.project, sources)
    mous = sorted({uid for uid, _ in kept})
    print(f"{len(kept)} public pointings in {len(mous)} member OUS", flush=True)
    with ThreadPoolExecutor(args.workers) as pool:
        listed = dict(zip(mous, pool.map(continuum_files, mous)))
    jobs = []
    for (uid, target), row in kept.items():
        url, size = listed[uid].get(target, ("", -1))
        row.update(file=url.rsplit("/", 1)[-1], bytes=size)
        if url:
            jobs.append((url, args.output_dir / row["file"]))
    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(lambda job: _http.download(*job, check=archive.is_fits), jobs))

    with open(args.output_dir / "continuum.csv", "w", newline="") as stream:
        fields = [
            "member_ous_uid",
            "proposal_id",
            "target",
            "ra",
            "dec",
            "sources",
            "file",
            "bytes",
        ]
        writer = csv.DictWriter(stream, fields)
        writer.writeheader()
        writer.writerows(
            sorted(kept.values(), key=lambda r: (r["member_ous_uid"], r["target"]))
        )
    print(
        f"{len(jobs)} of {len(kept)} pointings have a pipeline continuum image in {args.output_dir}"
    )


if __name__ == "__main__":
    main()
