from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute

from travel_partner.core.canonical_json import CanonicalJsonError, parse_strict_json_object
from travel_partner.core.errors import AppError, ErrorCode


def _classify_strict_json_error(exc: CanonicalJsonError) -> tuple[str, str]:
    message = str(exc)
    if "Duplicate JSON object key" in message:
        return ("json_duplicate_key", "Duplicate JSON object key is not permitted.")
    if "Non-finite JSON constant" in message:
        return ("json_non_finite", "Non-finite JSON constant is not permitted.")
    if "Top-level JSON value must be an object" in message:
        return ("dict_type", "Request body must be a JSON object.")
    return ("json_invalid", "Request body must be valid JSON.")


class StrictJsonRoute(APIRoute):
    """APIRoute validating raw JSON bodies via parse_strict_json_object before Pydantic parsing.

    Rejects duplicate JSON object keys, non-finite constants (NaN/Infinity), invalid UTF-8,
    and non-object top-level JSON on routes expecting a JSON object body without echoing raw input.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_handler = super().get_route_handler()
        requires_json_object = self.body_field is not None

        async def strict_handler(request: Request) -> Response:
            if requires_json_object and request.method in {"POST", "PUT", "PATCH"}:
                raw_body = await request.body()
                if raw_body:
                    try:
                        parse_strict_json_object(raw_body)
                    except CanonicalJsonError as exc:
                        issue_code, safe_message = _classify_strict_json_error(exc)
                        raise AppError(
                            code=ErrorCode.VALIDATION_ERROR,
                            detail="Request validation failed.",
                            validation_issues=(
                                {
                                    "field": "body",
                                    "code": issue_code,
                                    "message": safe_message,
                                },
                            ),
                        ) from None
            return await original_handler(request)

        return strict_handler
