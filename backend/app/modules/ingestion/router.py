"""Public ingestion route (docs/api.md, ADR-020).

Authenticated by the unguessable capture token only: no session, API key, or CSRF check.
The token is part of the path, so nothing here logs the path (logs use the route template).
"""

import logging
from datetime import datetime
from http import HTTPStatus
from typing import Any

from fastapi import APIRouter, Request, Response
from starlette.requests import ClientDisconnect

from app.common.envelope import success
from app.common.errors import AppError
from app.modules.endpoints.capture import CAPTURE_PATH_PREFIX, looks_like_capture_token
from app.modules.ingestion.dependencies import CaptureLimitsDep, IngestionServiceDep
from app.modules.ingestion.request_capture import (
    CapturedRequest,
    CaptureLimits,
    first_header,
    parse_content_length,
    read_bounded_body,
    select_headers,
    validate_query_string,
)
from app.modules.ingestion.service import capture_not_found

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ingestion"])


async def _capture(
    request: Request, limits: CaptureLimits, received_at: datetime
) -> CapturedRequest:
    headers = select_headers(request.scope["headers"], limits)
    query_string = validate_query_string(request.scope["query_string"])
    try:
        body = await read_bounded_body(
            request.stream(), parse_content_length(request.headers.get("content-length")), limits
        )
    except ClientDisconnect as exc:
        raise AppError("BAD_REQUEST", "Request body was incomplete.") from exc
    return CapturedRequest(
        method=request.method,
        query_string=query_string,
        headers=headers,
        content_type=first_header(headers, "content-type"),
        body=body,
        received_at=received_at,
    )


@router.post(CAPTURE_PATH_PREFIX + "{token}", status_code=HTTPStatus.ACCEPTED)
async def capture_webhook(
    token: str,
    request: Request,
    response: Response,
    limits: CaptureLimitsDep,
    service: IngestionServiceDep,
) -> dict[str, Any]:
    received_at = service.clock()
    # Cheap format check first: malformed tokens never cost a body read or a query.
    if not looks_like_capture_token(token):
        raise capture_not_found()
    # Read and bound the whole request before the transaction begins.
    captured = await _capture(request, limits, received_at)
    result = await service.ingest(token, captured)
    # Joins the request's ID to the event's, which the worker logs (ADR-039).
    logger.info(
        "event_captured",
        extra={"event_id": str(result.event_id), "duplicate": result.duplicate},
    )
    if result.duplicate:
        # Already stored: 200 so the provider stops retrying (ADR-022).
        response.status_code = HTTPStatus.OK
    return success({"event_id": str(result.event_id), "duplicate": result.duplicate})
