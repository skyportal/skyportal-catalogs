from unittest import TestCase

from astropy.table import Table
import numpy as np

from roman import footprints

SQUARE = "POLYGON ICRS 10.0 -5.0 10.1 -5.0 10.1 -4.9 10.0 -4.9"
ACROSS_ZERO = "POLYGON ICRS 359.95 1.0 0.05 1.0 0.05 1.1 359.95 1.1"


class FootprintTest(TestCase):
    def test_polygon_reads_stc_vertices(self):
        self.assertEqual(footprints.polygon(SQUARE).shape, (4, 2))

    def test_contains_inside_and_outside(self):
        vertices = footprints.polygon(SQUARE)
        hit = footprints.contains(vertices, [10.05, 10.2, 10.05], [-4.95, -4.95, -4.8])
        self.assertEqual(hit.tolist(), [True, False, False])

    def test_contains_across_ra_zero(self):
        vertices = footprints.polygon(ACROSS_ZERO)
        hit = footprints.contains(vertices, [0.01, 359.99, 0.2], [1.05, 1.05, 1.05])
        self.assertEqual(hit.tolist(), [True, True, False])

    def test_on_detector_filters_programs(self):
        table = Table(
            {
                "proposal_id": ["1083", "1059"],
                "s_ra": [10.05, 0.0],
                "s_dec": [-4.95, 1.05],
                "s_region": [SQUARE, ACROSS_ZERO],
            }
        )
        ra, dec = np.array([10.05, 0.01, 50.0]), np.array([-4.95, 1.05, 0.0])
        self.assertEqual(
            footprints.on_detector(ra, dec, table).tolist(), [True, True, False]
        )
        self.assertEqual(
            footprints.on_detector(ra, dec, table, ["1083"]).tolist(),
            [True, False, False],
        )
