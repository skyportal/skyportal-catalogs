# SkyPortal Catalogs

Scripts for reproducing catalogs published to SkyPortal. Keep the upstream data
references and transformations alongside each importer so the posted regions can
be traced back to the publications.

## Setup

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

## 3MAXI and MAXI Transients

[The MAXI importer](spatial/maxi.py) prepares **766** Spatial Catalog regions.
It downloads the [HEASARC 3MAXI survey](https://heasarc.gsfc.nasa.gov/W3Browse/maxi/maxigsc7yr.html)
and keeps the 763 detections with a positive statistical radius. The other 144
survey rows have a blank or zero radius.

- The survey circles combine the statistical and systematic terms in
  quadrature on the survey's positional sigma scale. The systematic terms are
  0.03° for the high-latitude subset and 0.05° for the low-latitude subset,
  following the original papers' matching methods.
  [Kawamuro et al., §4.1](https://maxi.riken.jp/references/Kawamuro2018.pdf) ·
  [Hori et al., §4.1](https://maxi.riken.jp/references/Hori2018.pdf)
- The three later discoveries combine the published 0.10° systematic term
  with each 90% statistical semi-axis in quadrature, assuming an independent
  isotropic Gaussian systematic. The resulting 90% regions are approximate.
  [MAXI J1820+070](https://www.astronomerstelegram.org/?read=11399) ·
  [MAXI J1535−571](https://www.astronomerstelegram.org/?read=10699) ·
  [MAXI J0637−430](https://www.astronomerstelegram.org/?read=13256)

The CSV records both input error terms and the combined geometry. Positions
and axes are in degrees and position angles run east of north. Survey circles
use equal axes so that the stored SkyPortal footprint uses the combined radius
as its boundary.

```sh
python -m spatial.maxi prepare --output data/maxi.csv
```

To build from a saved HEASARC TAP VOTable, pass `--survey-votable PATH` to
`prepare`. It needs the columns `name`, `ra`, `dec`, `error_radius`,
`catalog`, and `catalog_source_number` in catalog and source-number order.

The current Fritz catalog is shared with the **Sitewide Group**, ID 1.

## Fermi 4FGL-DR2

[The Fermi importer](spatial/fermi.py) reproduces the existing SkyPortal
subset of **3,637** sources. It keeps 95% localization ellipses with a
published semi-major axis under five arcminutes.
[Fermi LAT 10-year FITS catalog](https://fermi.gsfc.nasa.gov/ssc/data/access/lat/10yr_catalog/gll_psc_v27.fit) ·
[SkyPortal's Spatial Catalog recipe](https://github.com/skyportal/skyportal/blob/main/doc/spatial_catalog.md)

```sh
python -m spatial.fermi prepare --output data/4fgl-dr2.csv
```

Pass `--catalog-fits PATH` to prepare an existing copy of the FITS table offline.

## Import and verify

Set `SKYPORTAL_TOKEN` in the environment before calling SkyPortal. The token
needs **Upload data** and access to the destination group for uploads. Pass
the catalog module, CSV, base URL and group ID for your deployment.

```sh
python -m spatial.maxi verify --base-url https://fritz.science --input data/maxi.csv
python -m spatial.fermi verify --base-url https://fritz.science --input data/4fgl-dr2.csv
```

The Spatial Catalog API indexes footprints in the background. The importer
submits bounded batches and compares the stored geometry with the CSV.
For an interrupted import, wait for any pending server job to finish before
rerunning. The script can complete an existing catalog with identical entries
and stops if it finds conflicting geometry. Group selection applies when
creating a catalog.

```sh
python -m spatial.maxi upload --base-url https://fritz.science \
  --input data/maxi.csv --group-id 1
```

## Galaxy catalog recipes

Download the full FITS tables from the [REGALADE releases](https://github.com/htranin/regalade#data-access)
and the [NASA/IPAC NED-LVS release page](https://ned.ipac.caltech.edu/NED::LVS/).
Use the uncompressed FITS files so the scripts can read each table in chunks.
The NED-LVS input must include the `Diam`, `Diam_ba`, and `Diam_pa` columns
introduced in the April 2026 release.

```sh
python -m galaxy.regalade --catalog-fits data/regalade.fits --output data/regalade.csv
python -m galaxy.ned_lvs --catalog-fits data/NEDLVS.fits --output data/ned-lvs.csv
```

Both recipes use the [original SkyPortal FITS mappings](https://github.com/skyportal/skyportal/blob/4eddea523f7bb46354a838c1cc4071c355c0e9ca/skyportal/handlers/api/galaxy.py).
REGALADE converts log stellar masses to solar masses and derives the axis ratio
from the two axes. NED-LVS prefers the redshift-independent distance and its
uncertainty when available. It halves the published diameter to get the
semi-major axis. Missing values become empty CSV fields. Both recipes preserve
negative redshifts and omit rows with invalid names, coordinates, distances,
or distance and redshift uncertainties.

From a SkyPortal checkout with [PR #7438](https://github.com/skyportal/skyportal/pull/7438)
applied, run its operator CLI with your instance's database configuration.
The import creates the named catalog and refuses a name that already exists.

```sh
python -m tools.import_galaxies --catalog-name REGALADE --input /path/to/regalade.csv
python -m tools.import_galaxies --catalog-name NEDLVS --input /path/to/ned-lvs.csv
```

Pass `--group-id` for each group that should have access when creating a catalog.

## Download and upload over HTTPS

These commands require a SkyPortal deployment with the resumable catalog
upload API from [PR #7438](https://github.com/skyportal/skyportal/pull/7438) and
a `SKYPORTAL_TOKEN` with **System admin** access. Run them on your own machine.

```sh
python -m catalog_upload regalade --base-url https://skyportal.example.org
python -m catalog_upload ned-lvs --base-url https://skyportal.example.org
python -m catalog_upload simbad --base-url https://skyportal.example.org
```

The two Galaxy commands download the full FITS catalog, prepare a compressed
Galaxy CSV, upload it in chunks, and wait for SkyPortal to report the result.
Pass `--catalog-fits` to reuse a local FITS file or choose a different HTTPS
source. The defaults are REGALADE v2 and NASA/IPAC's current NED-LVS release.
Pass `--catalog-name` to set the destination Galaxy catalog name, and
`--group-id` for each group to grant access when creating a catalog.

The SIMBAD command exports `basic` and `ident` from the
[SIMBAD TAP service](https://simbad.cds.unistra.fr/simbad/sim-tap) and labels
the release with the newest `basic.update_date`. Pass `--tap` to export from a
mirror such as `https://simbad.idia.ac.za/simbad/sim-tap` or
`https://simbad.cfa.harvard.edu/simbad/sim-tap`, and `--release` to choose the
label. The export runs [the SIMBAD recipe](simbad/export.py) to fetch each table
in ranges of `oid`. Each response stays under the service's 2M-row cap, and any
range that reaches it is halved and fetched again. The recipe compares the row totals
with the service's counts. It drops identifiers whose object is missing from
`basic` and blanks out-of-range positions so the object still resolves by name.
The full export takes several hours. Rerun the same command to resume it.

```sh
python -m simbad.export --tap https://simbad.idia.ac.za/simbad/sim-tap \
  --output-dir data/simbad
```

To upload an existing matched pair instead, pass `--release`, `--basic`, and
`--ident` together. Both inputs can be local files or HTTPS URLs, as plain or
gzip-compressed CSV.

Downloads and prepared files are cached under `data/uploads` by default.
Keep the same cache and rerun the same command to resume a partial upload or
check an import that is still loading. Use a fresh `--cache-dir` and a new
`--catalog-name` to load a new NED-LVS release. Use an uncompressed FITS source
for either Galaxy recipe.

## Chandra Source Catalog

[The CSC exporter](points/csc.py) fetches the **407,806** master sources of the
[Chandra Source Catalog 2.1](https://cxc.cfa.harvard.edu/csc/) from its
[TAP service](https://cda.cfa.harvard.edu/csc21tap/). The service returns at most
100,000 rows per query, so the export fetches 10° slices of right ascension, splits
any slice that fills that limit, and checks the total against the service's row
count. It takes about two minutes.

SkyPortal stores each source as a point with its name and position. The
`object_type` is `X` for the 315,566 sources with a TRUE likelihood class and `X?`
for the 92,240 MARGINAL ones, following SIMBAD's mark for candidates. The CSV also
keeps the likelihood class and the 95% position error ellipse in arcseconds, which
SkyPortal does not store. Their major radii have a median of 1.2″ and a 95th
percentile of 6.9″, so compare a crossmatch's separation with them.

```sh
python -m points.csc --output data/csc/csc-2.1.csv.gz
```

The upload needs a SkyPortal deployment with point catalog uploads from
[PR #7698](https://github.com/skyportal/skyportal/pull/7698) and a `SKYPORTAL_TOKEN`
with **System admin** access. It loads release `2.1` of the catalog named
`Chandra Source Catalog`, so a later CSC release becomes a new release of the same
catalog. Pass `--points` to upload a prepared CSV instead of exporting again.

```sh
python -m catalog_upload csc --base-url https://fritz.science --group-id 1 \
  --points data/csc/csc-2.1.csv.gz
```

## ALMA and Roman archive downloads

These scripts pull archive data for comparing Roman imaging with ALMA. A sources CSV
has the columns `name`, `ra` and `dec`, with positions in degrees. Every script writes a
manifest next to its downloads and skips files already on disk, so rerunning a command
resumes it.

[The ALMA continuum script](alma/continuum.py) finds public ALMA pointings in one project, near
the sources, or both. With `--sources` it keeps only pointings whose field of view holds a
source. It downloads each pointing's pipeline continuum image (`*.cont.I.tt0.pbcor.fits`,
else `*.cont.I.pbcor.fits`) and lists the pointings in `continuum.csv`. The ALMA pipeline
images only some of the pointings in large projects, and the manifest leaves the file blank
for the others.

```sh
python -m alma.continuum --project 2019.1.01813.S --sources sources.csv \
  --output-dir data/alma/continuum/soda
```

[The ALMA line script](alma/lines.py) downloads small cutouts of spectral-line cubes, which
avoids fetching whole cubes. It keeps public cube pointings that hold a source and whose
`frequency_support` covers a requested line at `--vlsr`. It then reads the header of each of
their pipeline cubes to find the spectral window with the line. ALMA's
[SODA service](https://almascience.nrao.edu/soda/sync) cuts each such cube to `--radius`
arcsec around each source and `--half-width` km/s around the line. `cubes.csv` caches the
cube list so a rerun skips the header reads, and `cutouts.csv` lists the cutouts. For the
Orion example below, 136 cubes that total 249 GB give 3.8 GB of cutouts.

```sh
python -m alma.lines --sources sources.csv --line "12CO 2-1" --line "12CO 3-2" \
  --vlsr 10 --output-dir data/alma/lines/orion
```

[The Roman footprint script](roman/footprints.py) saves the detector outline of every public
Roman WFI L2 exposure from MAST's CAOM TAP service, leaving out dark, grism and prism
exposures. `roman.footprints.on_detector` then tells which positions land on a detector, optionally
for chosen programs. MAST marks complete TAP results with `QUERY_STATUS=OVERFLOW` as well, so
`_http.tap` treats a result as truncated only when it fills `MAXREC`.

```sh
python -m roman.footprints --output data/roman/l2_footprints.ecsv
```

```python
from roman import footprints

table = footprints.load("data/roman/l2_footprints.ecsv")
hit = footprints.on_detector(ra, dec, table, programs=["1083"])
```

## Post sources to a group

[The source poster](sources/post.py) adds sources to a SkyPortal group from a plan file with
one JSON object per line. An entry gives `key`, `name`, `ra` and `dec`, and optionally cutout
tiles (PNG files posted as labelled `cutout` thumbnails), a comment, an annotation and
photometry, all shared with the group. The poster joins the nearest existing source within
`--radius` arcsec, or creates one named `name`. Sources the plan itself created are never
joined, so close companions each get their own source. A source already in the group keeps its
tiles. The log records each step by `key`, so rerunning the command resumes a partial run, and
server errors are retried for about half an hour. Run it with `--dry-run` first to see which
entries join existing sources.

```sh
SKYPORTAL_TOKEN=... python -m sources.post plan.jsonl --base-url https://skyportal.example.org \
  --group-id 118 --dry-run
```

The module docstring shows the plan format.
