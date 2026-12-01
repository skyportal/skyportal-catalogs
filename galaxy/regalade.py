"""Prepare a Galaxy CSV from the REGALADE FITS table."""

import numpy as np

from ._fits import names, numeric, run_cli


def map_chunk(rows):
    major = numeric(rows["R1"])
    minor = numeric(rows["R2"])
    with np.errstate(invalid="ignore", divide="ignore"):
        axis_ratio = np.where(major > 0, minor / major, np.nan)

    return {
        "name": names(rows["name"]),
        "ra": numeric(rows["gal_ra"]),
        "dec": numeric(rows["gal_dec"]),
        "distmpc": numeric(rows["D"]),
        "distmpc_unc": numeric(rows["D_err"]),
        "redshift": numeric(rows["z"]),
        "mstar": np.power(10, numeric(rows["logM"])),
        "mag_w1": numeric(rows["W1mag"]),
        "mag_w2": numeric(rows["W2mag"]),
        "a": major,
        "b2a": axis_ratio,
        "pa": numeric(rows["PA"]),
    }


def rank(rows):
    """REGALADE can give one name to several nearby sources; keep the closest match."""
    return numeric(rows["match_offset"])


if __name__ == "__main__":
    run_cli("REGALADE", map_chunk, rank)
