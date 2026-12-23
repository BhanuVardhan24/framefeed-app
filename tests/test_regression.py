from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.regression import check_timeline_regression


def test_regular_request_remains_available():
    request = SimpleNamespace(headers={})

    check_timeline_regression(
        request=request,
        kind="all",
        role="web",
    )


def test_controlled_regression():
    request = SimpleNamespace(
        headers={
            "x-framefeed-drill": "phase16",
        }
    )

    with pytest.raises(HTTPException) as exc:
        check_timeline_regression(
            request=request,
            kind="all",
            role="web",
        )

    assert exc.value.status_code == 500

    assert exc.value.detail["code"] == "FF-V4-001"

    assert exc.value.detail["release"] == "v4"


@pytest.mark.parametrize(
    "kind",
    ["photos", "reels", "posts"],
)
def test_other_feeds_are_unaffected(kind):
    request = SimpleNamespace(
        headers={
            "x-framefeed-drill": "phase16",
        }
    )

    check_timeline_regression(
        request=request,
        kind=kind,
        role="web",
    )


def test_other_roles_are_unaffected():
    request = SimpleNamespace(
        headers={
            "x-framefeed-drill": "phase16",
        }
    )

    check_timeline_regression(
        request=request,
        kind="all",
        role="photos",
    )


def test_incorrect_drill_header_is_ignored():
    request = SimpleNamespace(
        headers={
            "x-framefeed-drill": "different",
        }
    )

    check_timeline_regression(
        request=request,
        kind="all",
        role="web",
    )
