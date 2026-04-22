"""
Structured error reporting — captures context for debugging.

Port of backend/src/lib/errors.ts.
Single integration point for Sentry/DataDog.
"""

from __future__ import annotations

import json
import logging
import traceback
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)


def report_error(
    error: Exception | str,
    *,
    component: str,
    operation: str,
    user: str | None = None,
    position_id: str | None = None,
    asset: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Report an error with structured context."""
    message = str(error)
    stack = traceback.format_exc() if isinstance(error, Exception) else None

    ctx: dict[str, Any] = {
        "level": "error",
        "ts": datetime.now(timezone.utc).isoformat(),
        "message": message,
        "component": component,
        "operation": operation,
    }
    if user:
        ctx["user"] = user
    if position_id:
        ctx["position_id"] = position_id
    if asset:
        ctx["asset"] = asset
    if details:
        ctx["details"] = details
    if stack and "NoneType" not in stack:
        ctx["stack"] = stack

    logger.error(json.dumps(ctx))

    # TODO: When Sentry DSN is configured:
    # import sentry_sdk
    # sentry_sdk.capture_exception(error, extras=ctx)


def report_warning(
    message: str,
    *,
    component: str,
    operation: str,
    user: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Report a warning (non-fatal) with structured context."""
    ctx: dict[str, Any] = {
        "level": "warn",
        "ts": datetime.now(timezone.utc).isoformat(),
        "message": message,
        "component": component,
        "operation": operation,
    }
    if user:
        ctx["user"] = user
    if details:
        ctx["details"] = details

    logger.warning(json.dumps(ctx))
