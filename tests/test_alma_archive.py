from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from astropy.io import fits
import numpy as np

from alma import archive
import _http

TOP = """<?xml version="1.0"?>
<VOTABLE version="1.3" xmlns="http://www.ivoa.net/xml/VOTable/v1.3">
 <RESOURCE type="results"><TABLE><FIELD name="ID" datatype="char" arraysize="*"/><DATA><TABLEDATA>
  <TR><TD>x</TD></TR></TABLEDATA></DATA></TABLE></RESOURCE>
 <RESOURCE type="meta" utype="adhoc:service" ID="tar1">
  <PARAM name="accessURL" datatype="char" arraysize="*" value="{base}/datalink?ID=P_uid___A001_X1_X2_001_of_001.tar"/>
 </RESOURCE>
 <RESOURCE type="meta" utype="adhoc:service" ID="aux">
  <PARAM name="accessURL" datatype="char" arraysize="*" value="{base}/datalink?ID=P_uid___A001_X1_X2_auxiliary.tar"/>
 </RESOURCE>
</VOTABLE>"""

FILES = """<?xml version="1.0"?>
<VOTABLE version="1.3" xmlns="http://www.ivoa.net/xml/VOTable/v1.3">
 <RESOURCE type="results"><TABLE>
  <FIELD name="access_url" datatype="char" arraysize="*"/>
  <FIELD name="content_length" datatype="long"/>
  <DATA><TABLEDATA>
   <TR><TD>{base}/files/member.uid___A001_X1_X2.HOPS_200_sci.spw25.cube.I.pbcor.fits</TD><TD>2880</TD></TR>
   <TR><TD>{base}/files/member.uid___A001_X1_X2._100__sci.spw25_27.cont.I.pbcor.fits</TD><TD/></TR>
   <TR><TD>{base}/files/member.uid___A001_X1_X2.J0541-0541_ph.spw25.mfs.I.pbcor.fits</TD><TD>10</TD></TR>
  </TABLEDATA></DATA></TABLE></RESOURCE>
</VOTABLE>"""


def cube_bytes():
    header = fits.Header()
    header["SIMPLE"] = True
    header["BITPIX"] = -32
    header["NAXIS"] = 3
    header["NAXIS1"], header["NAXIS2"], header["NAXIS3"] = 2, 2, 11
    header["CTYPE3"], header["CRVAL3"], header["CDELT3"], header["CRPIX3"] = (
        "FREQ",
        230.5e9,
        -1e6,
        6,
    )
    header["BMAJ"] = 0.25 / 3600
    hdu = fits.PrimaryHDU(np.zeros((11, 2, 2), np.float32), header)
    buffer = io.BytesIO()
    hdu.writeto(buffer)
    return buffer.getvalue()


class ArchiveHandler(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, format, *args):
        pass

    def send(self, body, kind="application/x-votable+xml"):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        base = f"http://127.0.0.1:{self.server.server_port}"
        ArchiveHandler.requests.append((url.path, query))
        if url.path == "/datalink" and query["ID"][0].endswith("_of_001.tar"):
            self.send(FILES.format(base=base).encode())
        elif url.path == "/datalink" and query["ID"][0].endswith("auxiliary.tar"):
            self.send_error(500)
        elif url.path == "/datalink":
            self.send(TOP.format(base=base).encode())
        elif url.path.startswith("/files/") or url.path == "/soda":
            self.send(cube_bytes(), "application/fits")
        else:
            self.send_error(404)


class DownHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        self.server.hits += 1
        self.send_error(self.server.code)


class AlmaArchiveTest(TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ArchiveHandler)
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        ArchiveHandler.requests = []

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_products_follow_only_the_product_tarballs(self):
        with patch.object(archive, "DATALINK", f"{self.base}/datalink"):
            files = archive.products("uid://A001/X1/X2")
        self.assertEqual([size for _, size in files], [2880, -1, 10])
        self.assertFalse(
            any(
                q["ID"][0].endswith("auxiliary.tar") for _, q in ArchiveHandler.requests
            )
        )

    def down_mirror(self, code):
        server = ThreadingHTTPServer(("127.0.0.1", 0), DownHandler)
        server.code, server.hits = code, 0
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_port}"

    def test_a_missing_mirror_hands_over_to_the_next(self):
        down, base = self.down_mirror(404)
        mirrors = [base, self.base]
        with (
            patch.object(archive, "MIRRORS", mirrors),
            patch.object(archive, "DATALINK", f"{base}/datalink"),
        ):
            files = archive.products("uid://A001/X1/X2")
            self.assertEqual([size for _, size in files], [2880, -1, 10])
            self.assertEqual(mirrors, [self.base, base])
            archive.get(f"{base}/files/cube.fits")
        self.assertEqual(down.hits, 1)

    def test_a_bad_request_stays_on_its_mirror(self):
        down, base = self.down_mirror(400)
        with patch.object(archive, "MIRRORS", [base, self.base]):
            with self.assertRaises(HTTPError):
                archive.get(f"{base}/soda")
        self.assertEqual(down.hits, 1)
        self.assertEqual(ArchiveHandler.requests, [])

    def test_target_names_match_obscore_after_normalizing(self):
        self.assertEqual(
            archive.target_of(
                "member.uid___A001_X1_X2.HOPS_200_sci.spw25.cube.I.pbcor.fits"
            ),
            "HOPS_200",
        )
        self.assertEqual(
            archive.target_of(
                "member.uid___A001_X1_X2._100__sci.spw25_27.cont.I.pbcor.fits"
            ),
            "100",
        )
        self.assertIsNone(
            archive.target_of(
                "member.uid___A001_X1_X2.J0541-0541_ph.spw25.mfs.I.pbcor.fits"
            )
        )
        self.assertEqual(archive.normalize("HOPS 200"), "HOPS_200")
        self.assertEqual(archive.normalize("100"), "100")

    def test_remote_range_reads_only_the_header(self):
        lo, hi, beam = archive.remote_range(f"{self.base}/files/cube.fits")
        self.assertAlmostEqual(lo, 230.495)
        self.assertAlmostEqual(hi, 230.505)
        self.assertAlmostEqual(beam, 0.25)

    def test_cutout_band_is_in_metres_and_ascending(self):
        params = archive.cutout_params("cube.fits", 83.8, -5.4, 8.0, 230.538, 40.0)
        lo, hi = map(float, params["BAND"].split())
        self.assertLess(lo, hi)
        self.assertAlmostEqual((lo + hi) / 2, 2.99792458e8 / 230.538e9, delta=1e-8)
        self.assertEqual(params["CIRCLE"], f"83.8 -5.4 {8.0 / 3600}")

    def test_download_keeps_fits_and_refuses_error_pages(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "cut.fits"
            size = _http.download(
                f"{self.base}/soda", path, params={"ID": "x"}, check=archive.is_fits
            )
            self.assertEqual(size, path.stat().st_size)
            with self.assertRaises(ValueError):
                archive.is_fits(b"<VOTABLE>error</VOTABLE>")

    def test_line_windows_come_from_frequency_support(self):
        support = "[229.50..231.40GHz,976.56kHz, 3.6mJy/beam@1.0km/s,77.1uJy/beam@native, XX YY] U [232.0..234.0GHz,...]"
        self.assertTrue(archive.in_band(support, archive.observed(230.538, 10.0)))
        self.assertFalse(archive.in_band(support, 220.0))


class ContainingTest(TestCase):
    def test_names_with_spaces_stay_whole(self):
        from astropy.table import Table

        pointings = Table(
            {"s_ra": [83.8, 90.0], "s_dec": [-5.4, 0.0], "s_fov": [0.01, 0.01]}
        )
        hits = archive.containing(
            pointings, ["SODA 1091", "k001"], [83.8, 83.8001], [-5.4, -5.4]
        )
        self.assertEqual(hits, [["SODA 1091", "k001"], []])
