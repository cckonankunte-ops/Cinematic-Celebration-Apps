"""Application error types and FastAPI exception handlers.

All errors return a consistent envelope: {"error": {"code": "...", "message": "..."}}.
Service code raises these typed exceptions; handlers map them to HTTP responses.
"""

from __future__ import annotations

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.logging import get_logger

log = get_logger("app.errors")


class AppError(Exception):
    """Base class for application errors mapped to an HTTP status + code."""

    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    code: str = "INTERNAL_ERROR"
    message: str = "An unexpected error occurred."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.message)
        if message:
            self.message = message


class SlotUnavailableError(AppError):
    status_code = status.HTTP_409_CONFLICT
    code = "SLOT_UNAVAILABLE"
    message = "This slot is already booked for the selected date."


class ItemInvalidError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "ITEM_INVALID"
    message = "One or more selected items are not valid for this location or date."


class BookingDateInPastError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "BOOKING_DATE_IN_PAST"
    message = "The booking date cannot be in the past."


class StartInPastError(AppError):
    """Customer/staff booked a start time at/before now (admins are exempt)."""

    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "START_IN_PAST"
    message = "The slot start time has already passed. Please pick a later slot."


class OutsideWorkingHoursError(AppError):
    """Slot/booking window falls outside the location's open-close window."""

    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "OUTSIDE_WORKING_HOURS"
    message = "The selected time is outside this location's working hours."


class BookingEndsAfterCloseError(AppError):
    """Usable end (start + duration, excluding cleaning buffer) exceeds close."""

    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "BOOKING_ENDS_AFTER_CLOSE"
    message = (
        "This booking would end after we close. "
        "Please choose a shorter duration or an earlier start."
    )


class LateBookingDisabledError(AppError):
    """Public booking at/after the cutoff while late booking is switched off."""

    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "LATE_BOOKING_DISABLED"
    message = "Online booking for this time is closed. Please contact us to book."


class AcceptRequiresAdvanceError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "ACCEPT_REQUIRES_ADVANCE"
    message = "Recorded payments are below the required advance for this plan."


class ValidationFailedError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "VALIDATION_ERROR"
    message = "The request failed validation."


class CouponInvalidError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "COUPON_INVALID"
    message = "The coupon code is not valid."


class CouponNotApplicableError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "COUPON_NOT_APPLICABLE"
    message = "The coupon cannot be applied to this booking."


class PaymentNotVoidableError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "PAYMENT_NOT_VOIDABLE"
    message = "This payment entry cannot be voided."


class PaymentAlreadyVoidedError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "PAYMENT_ALREADY_VOIDED"
    message = "This payment has already been voided."


class InvalidCredentialsError(AppError):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "INVALID_CREDENTIALS"
    message = "Invalid username or password."


class UnauthenticatedError(AppError):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "UNAUTHENTICATED"
    message = "Authentication is required."


class ForbiddenError(AppError):
    status_code = status.HTTP_403_FORBIDDEN
    code = "FORBIDDEN"
    message = "You do not have permission to perform this action."


class LocationAccessDeniedError(AppError):
    status_code = status.HTTP_403_FORBIDDEN
    code = "LOCATION_ACCESS_DENIED"
    message = "You do not have access to this location."


class OriginNotAllowedError(AppError):
    status_code = status.HTTP_403_FORBIDDEN
    code = "ORIGIN_NOT_ALLOWED"
    message = "Request origin is not allowed."


class NotFoundError(AppError):
    status_code = status.HTTP_404_NOT_FOUND
    code = "NOT_FOUND"
    message = "The requested resource was not found."


class GatewayUnavailableError(AppError):
    """The payment gateway could not be reached or is refusing our credentials.

    Network errors, timeouts, 5xx, rate limits and authentication failures all
    land here: nothing was charged and the caller may fall back to manual UPI.
    """

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "PAYMENT_GATEWAY_UNAVAILABLE"
    message = "Online payment is temporarily unavailable."


class GatewayRejectedError(AppError):
    """The gateway understood the request and refused it (a 4xx validation error)."""

    status_code = status.HTTP_502_BAD_GATEWAY
    code = "PAYMENT_GATEWAY_REJECTED"
    message = "The payment gateway rejected the request."


class WebhookSignatureError(AppError):
    """A webhook arrived with a missing or wrong signature."""

    status_code = status.HTTP_401_UNAUTHORIZED
    code = "WEBHOOK_SIGNATURE_INVALID"
    message = "Webhook signature verification failed."


class WebhookPayloadError(AppError):
    """A correctly signed webhook whose body we cannot read."""

    status_code = status.HTTP_400_BAD_REQUEST
    code = "WEBHOOK_PAYLOAD_INVALID"
    message = "The webhook payload could not be read."


def _envelope(code: str, message: str) -> dict[str, dict[str, str]]:
    return {"error": {"code": code, "message": message}}


def register_exception_handlers(app: FastAPI) -> None:
    """Attach handlers that render the consistent error envelope."""

    @app.exception_handler(AppError)
    async def _handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code, content=_envelope(exc.code, exc.message)
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content=_envelope("VALIDATION_ERROR", "The request failed validation."),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(_: Request, exc: Exception) -> JSONResponse:
        # Log the traceback without PII; return a generic 500.
        log.error("unhandled_exception", error_type=type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=_envelope("INTERNAL_ERROR", "An unexpected error occurred."),
        )
