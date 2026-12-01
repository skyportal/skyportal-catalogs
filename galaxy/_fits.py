"""Write mapped FITS columns to Galaxy CSV in bounded batches."""

import argparse
import csv
from contextlib import ExitStack
import gzip
from io import TextIOWrapper
from pathlib import Path
from tempfile import NamedTemporaryFile

from astropy.io import fits
import numpy as np


def names(column):
    values = np.asarray(column)
    if values.dtype.kind == "S":
        values = np.char.decode(values, "utf-8")
    return np.char.strip(values.astype("U"))


def numeric(column):
    return np.asarray(column, dtype=np.float64)


def valid_rows(mapped):
    """The legacy Galaxy row filters."""
    keep = (
        (mapped["name"] != "")
        & (mapped["ra"] >= 0)
        & (mapped["ra"] < 360)
        & (mapped["dec"] >= -90)
        & (mapped["dec"] <= 90)
    )
    for field in ("distmpc", "distmpc_unc", "redshift_error"):
        if field in mapped:
            keep &= ~(mapped[field] < 0)
    return keep


def one_row_per_name(table, map_chunk, rank, chunk_size):
    """Mark one valid row per name: the lowest rank, then the first in the file.

    SkyPortal rejects a Galaxy catalog that repeats a name. A missing rank sorts last.
    """
    found_names, ranks, positions = [], [], []
    for start in range(0, len(table), chunk_size):
        rows = table[start : start + chunk_size]
        mapped = map_chunk(rows)
        valid = np.nonzero(valid_rows(mapped))[0]
        found_names.append(np.char.encode(mapped["name"][valid], "utf-8"))
        ranks.append(
            np.zeros(len(valid)) if rank is None else numeric(rank(rows))[valid]
        )
        positions.append(valid + start)
    if not positions:
        return np.zeros(0, dtype=bool), 0

    found_names = np.concatenate(found_names)
    ranks = np.nan_to_num(np.concatenate(ranks), nan=np.inf)
    positions = np.concatenate(positions)
    # lexsort is stable, so equal ranks keep file order.
    order = np.lexsort((ranks, found_names))
    sorted_names = found_names[order]
    first = np.ones(len(order), dtype=bool)
    first[1:] = sorted_names[1:] != sorted_names[:-1]

    chosen = np.zeros(len(table), dtype=bool)
    chosen[positions[order[first]]] = True
    return chosen, len(positions) - int(first.sum())


def csv_columns(mapped, chosen=None):
    """Apply the legacy Galaxy row filters and encode missing fields as nulls."""
    keep = valid_rows(mapped)
    if chosen is not None:
        keep &= chosen

    for values in mapped.values():
        values = values[keep]
        if values.dtype.kind == "f":
            missing = ~np.isfinite(values)
            if missing.any():
                values = values.astype(object)
                values[missing] = None
        yield values


def write_catalog(source, output, map_chunk, chunk_size, *, compress=False, rank=None):
    """Write one CSV row per name and return the rows written and the repeats dropped.

    ``rank(rows)`` orders rows that share a name, lowest first.
    """
    if source.resolve() == output.resolve():
        raise ValueError("Input and output must be different files")
    if chunk_size <= 0:
        raise ValueError("Chunk size must be positive")

    # Compressed FITS cannot be memory-mapped. Unpack it first to keep RAM bounded.
    with source.open("rb") as stream:
        if stream.read(2) in (b"\x1f\x8b", b"BZ", b"PK", b"\xfd7", b"\x1f\x9d"):
            raise ValueError(
                "Unpack the catalog to a plain FITS file before conversion"
            )

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with fits.open(source, memmap=True, character_as_bytes=True) as hdus:
            if len(hdus) < 2 or not isinstance(hdus[1], fits.BinTableHDU):
                raise ValueError("Expected a FITS binary table in the first extension")
            table = hdus[1].data
            chosen, dropped = one_row_per_name(table, map_chunk, rank, chunk_size)
            with ExitStack() as stack:
                stream = stack.enter_context(
                    NamedTemporaryFile(mode="wb", dir=output.parent, delete=False)
                )
                temporary = Path(stream.name)
                binary = stream
                if compress:
                    binary = stack.enter_context(
                        gzip.GzipFile(
                            filename="",
                            mode="wb",
                            fileobj=stream,
                            compresslevel=1,
                            mtime=0,
                        )
                    )
                writer = csv.writer(
                    stack.enter_context(
                        TextIOWrapper(binary, encoding="utf-8", newline="")
                    )
                )
                count = 0
                for start in range(0, len(table), chunk_size):
                    mapped = map_chunk(table[start : start + chunk_size])
                    if start == 0:
                        writer.writerow(mapped)
                    columns = list(
                        csv_columns(mapped, chosen[start : start + chunk_size])
                    )
                    writer.writerows(zip(*columns, strict=True))
                    count += len(columns[0])

            if count == 0:
                raise ValueError("No valid galaxy rows found")
            temporary.replace(output)
            return count, dropped
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def repeats_note(dropped):
    return f", dropping {dropped:,} rows that repeat a name" if dropped else ""


def run_cli(label, map_chunk, rank=None):
    parser = argparse.ArgumentParser(description=f"Prepare {label} Galaxy CSV")
    parser.add_argument("--catalog-fits", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--chunk-size", type=int, default=100_000)
    args = parser.parse_args()
    try:
        count, dropped = write_catalog(
            args.catalog_fits, args.output, map_chunk, args.chunk_size, rank=rank
        )
    except (OSError, KeyError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Wrote {count:,} {label} galaxies to {args.output}{repeats_note(dropped)}")
