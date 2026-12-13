"""Promises the agent made in the conversation, checked whether or not a tool was called."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from basecognition.checks import Status


class CommitmentStatus(StrEnum):
    FULFILLED = "fulfilled"
    DONE_OUTSIDE_AGENT = "done_outside_agent"
    ACTION_FAILED = "action_failed"
    NOT_ATTEMPTED = "not_attempted"
    PENDING = "pending"


class Commitment(BaseModel):
    """A promise or "done" statement pulled from the transcript."""

    text: str
    action_type: str
    fields: dict[str, Any]


def evaluate_commitment(
    commitment: Commitment,
    *,
    matched_action_status: Status | None,
    search_matches: list[dict[str, Any]] | None,
    deadline_passed: bool,
) -> CommitmentStatus:
    """Decide a promise from its matched action, or from a search of the source system."""
    if matched_action_status is not None:
        if matched_action_status == Status.CONFIRMED:
            return CommitmentStatus.FULFILLED
        if matched_action_status == Status.FAILED:
            return CommitmentStatus.ACTION_FAILED
        return CommitmentStatus.PENDING
    if search_matches:
        return CommitmentStatus.DONE_OUTSIDE_AGENT
    return CommitmentStatus.NOT_ATTEMPTED if deadline_passed else CommitmentStatus.PENDING
