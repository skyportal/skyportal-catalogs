import csv
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from astropy.table import Table
import numpy as np

from galaxy import regalade
from galaxy._fits import write_catalog


def regalade_table(rows):
    names, ras, offsets = zip(*rows)
    count = len(rows)
    blank = np.full(count, np.nan)
    return Table(
        {
            "name": list(names),
            "gal_ra": np.array(ras, dtype=float),
            "gal_dec": np.zeros(count),
            "D": np.full(count, 100.0),
            "D_err": np.ones(count),
            "z": np.full(count, 0.02),
            "logM": np.full(count, 10.0),
            "W1mag": blank,
            "W2mag": blank,
            "R1": np.ones(count),
            "R2": np.ones(count),
            "PA": blank,
            "match_offset": np.array(offsets, dtype=float),
        }
    )


class OneRowPerNameTest(TestCase):
    def test_regalade_keeps_the_closest_valid_match_for_each_name(self):
        table = regalade_table(
            [
                ("A", 10, 4.0),
                ("B", 20, np.nan),
                ("A", 11, 0.5),
                ("B", 21, np.nan),
                ("C", 400, 0.1),
                ("C", 30, 2.0),
                (" D ", 40, np.nan),
                ("D", 41, 1.0),
                ("E", 50, np.nan),
            ]
        )
        with TemporaryDirectory() as directory:
            source = Path(directory) / "regalade.fits"
            output = Path(directory) / "regalade.csv"
            table.write(source)

            counts = write_catalog(
                source, output, regalade.map_chunk, 2, rank=regalade.rank
            )

            with output.open(newline="") as stream:
                written = [
                    (row["name"], float(row["ra"])) for row in csv.DictReader(stream)
                ]

        self.assertEqual(counts, (5, 3))
        self.assertEqual(
            written, [("B", 20.0), ("A", 11.0), ("C", 30.0), ("D", 41.0), ("E", 50.0)]
        )
