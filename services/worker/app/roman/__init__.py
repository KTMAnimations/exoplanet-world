"""Roman photometry, candidate search and reproducible evidence."""

from typing import Literal, get_args

RampPolicy = Literal["strict", "recovered", "partial", "uniform"]
RAMP_POLICIES = get_args(RampPolicy)
