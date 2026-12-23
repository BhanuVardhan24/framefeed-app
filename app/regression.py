import logging

from fastapi import HTTPException, Request

logger = logging.getLogger("uvicorn.error")

DRILL_HEADER = "x-framefeed-drill"
DRILL_VALUE = "phase16"


def check_timeline_regression(
    request: Request,
    kind: str,
    role: str,
) -> None:
    if role != "web":
        return

    if kind != "all":
        return

    if request.headers.get(DRILL_HEADER) != DRILL_VALUE:
        return

    logger.error(
        "FRAMEFEED_V4_REGRESSION "
        "release=v4 "
        "service=web "
        "endpoint=/feed/all "
        "error_code=FF-V4-001 "
        "reason=simulated_timeline_dependency_failure"
    )

    raise HTTPException(
        status_code=500,
        detail={
            "error": "Timeline temporarily unavailable",
            "code": "FF-V4-001",
            "release": "v4",
        },
    )
