from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest import TestCase
from urllib.parse import parse_qs, urlsplit

import _http

VOTABLE = """<?xml version="1.0"?>
<VOTABLE version="1.3" xmlns="http://www.ivoa.net/xml/VOTable/v1.3">
 <RESOURCE type="results">
  <INFO name="QUERY_STATUS" value="{status}">{message}</INFO>
  <TABLE><FIELD name="n" datatype="int"/><DATA><TABLEDATA>{rows}</TABLEDATA></DATA></TABLE>
  <INFO name="QUERY_STATUS" value="OVERFLOW"/>
 </RESOURCE>
</VOTABLE>"""


class TapHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        query = parse_qs(urlsplit(self.path).query)
        adql = query["QUERY"][0]
        status, message = (
            ("ERROR", "no such table") if "missing" in adql else ("OK", "")
        )
        rows = "".join(f"<TR><TD>{i}</TD></TR>" for i in range(3))
        body = VOTABLE.format(status=status, message=message, rows=rows).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-votable+xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TapTest(TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), TapHandler)
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/sync"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_overflow_status_below_maxrec_is_a_complete_result(self):
        self.assertEqual(len(_http.tap(self.url, "SELECT n FROM t", maxrec=10)), 3)

    def test_result_that_fills_maxrec_raises(self):
        with self.assertRaises(_http.TapError):
            _http.tap(self.url, "SELECT n FROM t", maxrec=3)

    def test_error_status_raises(self):
        with self.assertRaises(_http.TapError):
            _http.tap(self.url, "SELECT n FROM missing", maxrec=10)
