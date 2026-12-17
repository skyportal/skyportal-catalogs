"""Post sources with cutout tiles, comments, annotations and photometry to a SkyPortal group.

    SKYPORTAL_TOKEN=... python -m sources.post plan.jsonl --base-url https://orcusgate.org \
        --group-id 118 [--log plan.log.json] [--radius 1] [--dry-run] [--limit N]

The plan holds one JSON object per line:

    {"key": "SODA 960", "name": "Roman-J053618.48-062038.7", "ra": 84.077, "dec": -6.344,
     "tiles": [{"label": "Roman F213", "file": "tiles/SODA_960_1.png"}],
     "comment": "...", "comments": [{"text": "...", "attachment": "figs/co.png"}],
     "annotation": {"origin": "...", "data": {...}},
     "photometry": {"instrument_id": 302, "origin": "...", "magsys": "ab", "mjd": [...],
                    "flux": [...], "fluxerr": [...], "filter": [...], "zp": [...]},
     "spectra": [{"instrument_id": 302, "observed_at": "...", "wavelengths": [...],
                  "fluxes": [...], "errors": [...], "units": "erg/s/cm/cm/AA", "label": "..."}],
     "redshift": {"redshift": 1.29, "redshift_error": 0.0001, "redshift_origin": "DESI DR1"}}

Every field after dec is optional, and tile and attachment files resolve relative to the plan.
Each entry joins the nearest existing source within --radius arcsec, or else creates a source
named `name`; an entry with "obj_id" joins that source and needs no name or position. Sources created by this plan are never joined, so a companion closer than the radius
gets its own source. A source already in the group keeps its tiles. The log records each step
by key, so rerunning the command resumes where it stopped and skips entries already done.
The redshift is set only on sources the plan creates, so an existing source keeps its own.
"""

import argparse
import base64
import json
import os
from http.client import HTTPException
from pathlib import Path
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

# SkyPortal deployments can be away for over ten minutes, so server errors retry for about half an hour
WAITS = (2, 4, 8, 16, 32, 60, 120, 240, 300, 300, 300, 300, 300)
# nginx rate limits answer 429 without Retry-After; a short fixed wait keeps a run at the limit
RATE_WAIT, RATE_TRIES = 1.5, 400
PAGE = 500


class SkyPortal:
    def __init__(self, base_url, token, waits=WAITS, rate_wait=RATE_WAIT):
        url = urlsplit(base_url)
        loopback = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if (
            not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
            or not (url.scheme == "https" or (url.scheme == "http" and loopback))
        ):
            raise ValueError("Use an HTTPS SkyPortal URL (HTTP is allowed on loopback)")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.waits = waits
        self.rate_wait = rate_wait

    def request(self, method, path, payload=None, params=None):
        url = self.base_url + path + (f"?{urlencode(params)}" if params else "")
        body = (
            None if payload is None else json.dumps(payload, allow_nan=False).encode()
        )
        waits, limited = iter(self.waits), 0
        while True:
            request = Request(
                url, method=method, data=body, headers={"Accept": "application/json"}
            )
            request.add_unredirected_header("Authorization", f"token {self.token}")
            if body is not None:
                request.add_header("Content-Type", "application/json")
            try:
                with urlopen(request, timeout=120) as response:
                    result = json.load(response)
                break
            except HTTPError as error:
                with error:
                    message = error.read(500).decode(errors="replace")
                if error.code == 429 and limited < RATE_TRIES:
                    limited += 1
                    sleep(self.rate_wait)
                    continue
                if error.code not in {408, 500, 502, 503, 504}:
                    raise ValueError(
                        f"SkyPortal HTTP {error.code} on {method} {path}: {message}"
                    ) from None
            # a proxy page in place of JSON is an outage too
            except (URLError, TimeoutError, HTTPException, json.JSONDecodeError):
                pass
            wait = next(waits, None)
            if wait is None:
                raise ValueError(f"SkyPortal {method} {path}: still failing")
            sleep(wait)
        if result.get("status") != "success":
            raise ValueError(
                f"SkyPortal {method} {path}: {result.get('message', 'request failed')}"
            )
        return result.get("data")

    def group_sources(self, group_id):
        ids, page = set(), 1
        while True:
            data = self.request(
                "GET",
                "/api/sources",
                params={
                    "group_ids": group_id,
                    "numPerPage": PAGE,
                    "pageNumber": page,
                    "includeThumbnails": "false",
                },
            )
            ids |= {s["id"] for s in data["sources"]}
            if len(data["sources"]) < PAGE:
                return ids
            page += 1

    def near(self, ra, dec, radius):
        data = self.request(
            "GET",
            "/api/sources",
            params={
                "ra": ra,
                "dec": dec,
                "radius": radius / 3600,
                "numPerPage": 5,
                "includeThumbnails": "false",
            },
        )
        return [s["id"] for s in data["sources"]]


def read_plan(path):
    with Path(path).open(encoding="utf-8") as source:
        plan = [json.loads(line) for line in source if line.strip()]
    keys = [e["key"] for e in plan]
    if len(set(keys)) != len(keys):
        raise ValueError("Plan keys must be unique")
    return plan


def post(
    client,
    plan,
    group_id,
    log_path,
    base_dir=".",
    radius=1.0,
    dry_run=False,
    limit=None,
):
    log_path = Path(log_path)
    done = json.loads(log_path.read_text()) if log_path.exists() else {}
    in_group = client.group_sources(group_id)
    created = {
        s["obj_id"] for s in done.values() if s.get("created") and s.get("obj_id")
    }

    def save():
        log_path.write_text(json.dumps(done, indent=1))

    n = 0
    for entry in plan:
        key = entry["key"]
        state = done.get(key, {})
        if state.get("complete"):
            continue
        if limit is not None and n >= limit:
            break
        n += 1
        obj = state.get("obj_id")
        if obj:
            had = state.get("had", False)
        elif entry.get("obj_id"):
            obj = entry["obj_id"]
            had = obj in in_group
        else:
            near = [
                i
                for i in client.near(entry["ra"], entry["dec"], radius)
                if i not in created
            ]
            obj = near[0] if near else None
            had = obj in in_group
        tiles = entry.get("tiles") or []
        phot = entry.get("photometry")
        print(
            key,
            "->",
            obj or entry["name"],
            "in group" if had else ("existing" if obj else "new"),
            len(tiles),
            "tiles",
            len(phot["mjd"]) if phot else 0,
            "points",
            flush=True,
        )
        if dry_run:
            continue
        if not obj:
            obj = client.request(
                "POST",
                "/api/sources",
                {
                    "id": entry["name"],
                    "ra": entry["ra"],
                    "dec": entry["dec"],
                    "group_ids": [group_id],
                },
            )["id"]
            state["created"] = True
            created.add(obj)
        elif not had and not state.get("joined"):
            try:
                client.request(
                    "POST",
                    "/api/source_groups",
                    {"objId": obj, "inviteGroupIds": [group_id]},
                )
            except ValueError as error:
                # another upload can save it to the group after in_group was read
                if "already saved to group" not in str(error):
                    raise
        state.update(obj_id=obj, had=had, joined=True)
        done[key] = state
        save()
        # "+" is literal in a path, and SkyPortal routes reject %2B
        path = quote(obj, safe="+")
        if tiles and not had and not state.get("tiles"):
            for t in tiles:
                data = base64.b64encode(
                    (Path(base_dir) / t["file"]).read_bytes()
                ).decode()
                client.request(
                    "POST",
                    "/api/thumbnail",
                    {
                        "obj_id": obj,
                        "ttype": "cutout",
                        "label": t["label"],
                        "data": data,
                    },
                )
            state["tiles"] = True
            save()
        notes = [{"text": entry["comment"]}] if entry.get("comment") else []
        notes += entry.get("comments") or []
        posted = state.get("comments", int(bool(state.get("comment"))))
        for note in notes[posted:]:
            payload = {"text": note["text"], "group_ids": [group_id]}
            if note.get("attachment"):
                file = Path(base_dir) / note["attachment"]
                body = base64.b64encode(file.read_bytes()).decode()
                payload["attachment"] = {"body": body, "name": file.name}
            client.request("POST", f"/api/sources/{path}/comments", payload)
            posted += 1
            state["comments"] = posted
            save()
        a = entry.get("annotation")
        if a and not state.get("annotation"):
            client.request(
                "POST",
                f"/api/sources/{path}/annotations",
                {"origin": a["origin"], "data": a["data"], "group_ids": [group_id]},
            )
            state["annotation"] = True
            save()
        if phot and len(phot["mjd"]) and not state.get("photometry"):
            client.request(
                "POST",
                "/api/photometry",
                {**phot, "obj_id": obj, "group_ids": [group_id]},
            )
            state["photometry"] = True
            save()
        z = entry.get("redshift")
        if z and state.get("created") and not state.get("redshift"):
            client.request("PATCH", f"/api/sources/{path}", z)
            state["redshift"] = True
            save()
        spectra = entry.get("spectra") or []
        for spec in spectra[state.get("spectra", 0) :]:
            client.request(
                "POST", "/api/spectra", {**spec, "obj_id": obj, "group_ids": [group_id]}
            )
            state["spectra"] = state.get("spectra", 0) + 1
            save()
        state["complete"] = True
        save()
    print(n, "processed")
    return done


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("plan", type=Path)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--group-id", type=int, required=True)
    ap.add_argument("--log", type=Path, help="resume log (default: <plan>.log.json)")
    ap.add_argument(
        "--radius", type=float, default=1.0, help="arcsec to an existing source"
    )
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    client = SkyPortal(args.base_url, os.environ["SKYPORTAL_TOKEN"])
    post(
        client,
        read_plan(args.plan),
        args.group_id,
        args.log or args.plan.with_suffix(".log.json"),
        base_dir=args.plan.parent,
        radius=args.radius,
        dry_run=args.dry_run,
        limit=args.limit,
    )


if __name__ == "__main__":
    main()
