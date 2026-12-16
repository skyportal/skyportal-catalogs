import csv
import gzip
import io
import re
from unittest import TestCase
from unittest.mock import patch

from astropy.table import MaskedColumn, Table

import _http
from points import csc

SOURCES = [
    ("2CXO J000000.0+004331", 0.5, 0.72, 0.61, 0.50, 40.3, "TRUE"),
    ("2CXO J000001.0+004331", 1.5, 0.72, 1.73, 1.73, 0.0, "MARGINAL"),
    ("2CXO J000002.0+004331", 2.5, 0.72, None, None, None, "TRUE"),
    ("2CXO J120000.0-300000X", 180.0, -30.0, 3.2, 2.1, 12.0, "TRUE"),
]


def fake_tap(sources, maxrec):
    queries = []

    def tap(url, adql, method="GET", maxrec=None):
        queries.append(adql)
        if "COUNT(*)" in adql:
            return Table(rows=[(len(sources),)], names=("n",))
        start, stop = map(float, re.search(r"ra >= (\S+) AND ra < (\S+)", adql).groups())
        rows = [source for source in sources if start <= source[1] < stop]
        if len(rows) >= maxrec:
            raise _http.TapTruncated(adql)
        columns = list(zip(*rows)) if rows else [[]] * len(csc.COLUMNS)
        table = Table()
        for name, values in zip(csc.COLUMNS, columns):
            if name.startswith("err_"):
                table[name] = MaskedColumn(
                    [0.0 if value is None else value for value in values],
                    mask=[value is None for value in values],
                    dtype=float,
                )
            else:
                table[name] = list(values) or Table.Column([], dtype=str)
        return table

    return tap, queries


class CscExportTest(TestCase):
    def test_export_splits_full_slices_and_maps_likelihood(self):
        tap, queries = fake_tap(SOURCES, maxrec=3)
        with patch.object(csc, "MAXREC", 3), patch("_http.tap", tap):
            rows = csc.export("https://example.org/tap")
        self.assertEqual([row["name"] for row in rows], [row[0] for row in SOURCES])
        self.assertEqual(
            [row["object_type"] for row in rows], ["X", "X?", "X", "X"]
        )
        self.assertIsNone(rows[2]["err_ellipse_r0_arcsec"])
        # The first 10-degree slice holds three sources and is fetched in halves.
        self.assertTrue(any("ra < 5.0" in query for query in queries))

        stream = io.BytesIO()
        csc.write_csv(rows, stream, compress=True)
        lines = list(csv.DictReader(io.StringIO(gzip.decompress(stream.getvalue()).decode())))
        self.assertEqual(tuple(lines[0]), csc.CSV_FIELDS)
        self.assertEqual(lines[1]["err_ellipse_r0_arcsec"], "1.73")
        self.assertEqual(lines[2]["err_ellipse_r0_arcsec"], "")
        self.assertEqual(lines[3]["name"], "2CXO J120000.0-300000X")

    def test_count_mismatch_raises(self):
        tap, _ = fake_tap(SOURCES, maxrec=10)

        def short(url, adql, method="GET", maxrec=None):
            table = tap(url, adql, method, maxrec)
            if "COUNT(*)" in adql:
                table["n"][0] += 1
            return table

        with patch("_http.tap", short), self.assertRaisesRegex(ValueError, "has 5"):
            csc.export("https://example.org/tap")

    def test_unknown_likelihood_class_raises(self):
        broken = [(*SOURCES[0][:-1], "MAYBE")]
        tap, _ = fake_tap(broken, maxrec=10)
        with patch("_http.tap", tap), self.assertRaisesRegex(ValueError, "MAYBE"):
            csc.export("https://example.org/tap")
