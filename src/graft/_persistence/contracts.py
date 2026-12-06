"""Static shapes of existing durable work; no validation, conversion or schema."""
from typing import Any, Literal, NotRequired, TypedDict


class CremSiteClaim(TypedDict):
    kind: Literal['crem_site']
    parent_pose: int
    site: str
    owner: int


class BatchClaim(TypedDict):
    kind: Literal['batch']
    id: int
    parent_pose: int
    cursor: str | int
    stop: str | int
    iteration: NotRequired[int]


class ProbeReport(TypedDict, total=False):
    status: str
    reason: str
    budget_interrupted: bool
    crem_candidates: list[dict[str, Any]]
    crem_radius: int
    crem_radius_attempts: list[dict[str, int]]
