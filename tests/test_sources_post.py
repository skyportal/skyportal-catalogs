from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from math import cos, hypot, radians
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from urllib.parse import parse_qs, urlsplit

from sources.post import SkyPortal, post, read_plan


class FakeSkyPortal(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def reply(self, data=None, code=200, raw=None):
        payload = raw or json.dumps({"status": "success", "data": data}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        db = self.server.db
        if "group_ids" in q:
            ids = sorted(i for i, s in db.items() if int(q["group_ids"]) in s["groups"])
            page, per = int(q["pageNumber"]), int(q["numPerPage"])
            self.reply(
                {"sources": [{"id": i} for i in ids[(page - 1) * per : page * per]]}
            )
            return
        ra, dec, r = float(q["ra"]), float(q["dec"]), float(q["radius"])

        def sep(s):
            return hypot((s["ra"] - ra) * cos(radians(dec)), s["dec"] - dec)

        near = sorted((sep(s), i) for i, s in db.items() if sep(s) <= r)
        self.reply({"sources": [{"id": i} for _, i in near]})

    def do_PATCH(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, body))
        self.reply({})

    def do_POST(self):
        if self.headers.get("Authorization") != "token test":
            self.reply(code=401)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, body))
        path, db = self.path, self.server.db
        if path == "/api/photometry" and self.server.outage:
            self.server.outage -= 1
            self.reply(code=502, raw=b"<html>Bad Gateway</html>")
            return
        if path == "/api/sources":
            db[body["id"]] = {
                "ra": body["ra"],
                "dec": body["dec"],
                "groups": set(body["group_ids"]),
            }
            self.reply({"id": body["id"]})
        elif path == "/api/source_groups":
            groups = db[body["objId"]]["groups"]
            if set(body["inviteGroupIds"]) <= groups:
                message = (
                    f"Source already saved to group w/ ID {body['inviteGroupIds'][0]}"
                )
                self.reply(
                    code=400,
                    raw=json.dumps({"status": "error", "message": message}).encode(),
                )
                return
            groups |= set(body["inviteGroupIds"])
            self.reply({})
        else:
            self.reply({"id": len(self.server.calls)})


class PostTest(TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSkyPortal)
        self.server.db = {
            "known-in-group": {"ra": 10.0, "dec": 0.0, "groups": {118}},
            "known-elsewhere": {"ra": 20.0, "dec": 0.0, "groups": {5}},
        }
        self.server.calls, self.server.outage = [], 1
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.client = SkyPortal(
            f"http://127.0.0.1:{self.server.server_port}",
            "test",
            waits=(0, 0),
            rate_wait=0,
        )
        self.dir = TemporaryDirectory()
        self.root = Path(self.dir.name)
        (self.root / "t.png").write_bytes(b"png")
        phot = {
            "instrument_id": 302,
            "origin": "o",
            "magsys": "ab",
            "mjd": [1.0],
            "flux": [2.0],
            "fluxerr": [0.1],
            "filter": ["f213"],
            "zp": [31.4],
        }
        extras = {
            "tiles": [{"label": "Roman F213", "file": "t.png"}],
            "comment": "c",
            "annotation": {"origin": "a", "data": {"x": 1}},
            "photometry": phot,
        }
        plan = [
            {"key": "new", "name": "S-new", "ra": 30.0, "dec": 0.0, **extras},
            {
                "key": "companion",
                "name": "S-companion",
                "ra": 30.0001,
                "dec": 0.0,
                **extras,
            },
            {"key": "in group", "name": "S-x", "ra": 10.0, "dec": 0.0, **extras},
            {"key": "elsewhere", "name": "S-y", "ra": 20.0, "dec": 0.0, **extras},
        ]
        (self.root / "plan.jsonl").write_text(
            "".join(json.dumps(e) + "\n" for e in plan)
        )
        self.plan = read_plan(self.root / "plan.jsonl")
        self.log = self.root / "plan.log.json"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dir.cleanup()

    def run_post(self, **kw):
        return post(self.client, self.plan, 118, self.log, base_dir=self.root, **kw)

    def paths(self):
        return [p for p, _ in self.server.calls]

    def test_creates_joins_and_keeps_tiles_of_group_members(self):
        done = self.run_post()
        db = self.server.db
        self.assertEqual(done["new"]["obj_id"], "S-new")
        self.assertEqual(done["companion"]["obj_id"], "S-companion")
        self.assertEqual(done["in group"]["obj_id"], "known-in-group")
        self.assertEqual(done["elsewhere"]["obj_id"], "known-elsewhere")
        self.assertIn(118, db["known-elsewhere"]["groups"])
        tiles = [b["obj_id"] for p, b in self.server.calls if p == "/api/thumbnail"]
        self.assertEqual(tiles, ["S-new", "S-companion", "known-elsewhere"])
        self.assertEqual(self.paths().count("/api/source_groups"), 1)
        phot = [b for p, b in self.server.calls if p == "/api/photometry"]
        self.assertEqual(len(phot), 5)  # one 502 page, then one per entry
        self.assertEqual(phot[-1]["group_ids"], [118])
        self.assertTrue(all(s["complete"] for s in done.values()))

    def test_source_saved_to_group_by_another_upload(self):
        snapshot = self.client.group_sources(118)
        self.server.db["known-elsewhere"]["groups"].add(118)
        self.client.group_sources = lambda group_id: snapshot
        done = self.run_post()
        self.assertEqual(done["elsewhere"]["obj_id"], "known-elsewhere")
        self.assertTrue(all(s["complete"] for s in done.values()))

    def test_rerun_posts_nothing(self):
        self.run_post()
        n = len(self.server.calls)
        self.run_post()
        self.assertEqual(len(self.server.calls), n)

    def test_dry_run_and_limit(self):
        self.run_post(dry_run=True)
        self.assertEqual(self.server.calls, [])
        self.run_post(limit=1)
        self.assertEqual(json.loads(self.log.read_text()).keys(), {"new"})

    def test_obj_id_entry_posts_comments_with_attachments_once(self):
        plan = [
            {
                "key": "note",
                "obj_id": "known-in-group",
                "comments": [{"text": "a"}, {"text": "b", "attachment": "t.png"}],
            }
        ]
        post(self.client, plan, 118, self.log, base_dir=self.root)
        post(self.client, plan, 118, self.log, base_dir=self.root)
        posts = self.server.calls
        self.assertEqual(
            [p for p, _ in posts], ["/api/sources/known-in-group/comments"] * 2
        )
        self.assertNotIn("attachment", posts[0][1])
        self.assertEqual(posts[1][1]["attachment"], {"body": "cG5n", "name": "t.png"})

    def test_spectra_post_once_and_redshift_only_on_created_sources(self):
        spec = {"instrument_id": 302, "wavelengths": [1.0], "fluxes": [2.0]}
        z = {"redshift": 1.29, "redshift_origin": "DESI DR1"}
        plan = [
            {
                "key": "new",
                "name": "S+z",
                "ra": 40.0,
                "dec": 0.0,
                "redshift": z,
                "spectra": [spec, spec],
            },
            {
                "key": "old",
                "obj_id": "known-in-group",
                "redshift": z,
                "spectra": [spec],
            },
        ]
        post(self.client, plan, 118, self.log, base_dir=self.root)
        post(self.client, plan, 118, self.log, base_dir=self.root)
        calls = [(p, b) for p, b in self.server.calls if p != "/api/sources"]
        self.assertEqual(
            [p for p, _ in calls],
            ["/api/sources/S+z", "/api/spectra", "/api/spectra", "/api/spectra"],
        )
        self.assertEqual(calls[0][1], z)
        self.assertEqual(calls[1][1]["obj_id"], "S+z")
        self.assertEqual(calls[3][1]["obj_id"], "known-in-group")
        self.assertEqual(calls[3][1]["group_ids"], [118])

    def test_rejects_plain_http_off_loopback(self):
        with self.assertRaises(ValueError):
            SkyPortal("http://skyportal.example.org", "test")
