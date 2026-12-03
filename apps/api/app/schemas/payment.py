"""Payment ledger schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

# Channels staff may choose by hand. ``cashfree`` is written only by the gateway.
ManualChannel = Literal["cash", "shop_qr", "pos", "advance_qr", "other"]

# The usual method for each channel; used when a client sends only the channel.
CHANNEL_DEFAULT_METHOD: dict[str, str] = {
    "cash": "cash",
    "shop_qr": "upi",
    "pos": "card",
    "advance_qr": "upi",
    "other": "other",
}


def check_cash_pairing(method: str, channel: str | None) -> None:
    """Cash method and cash channel go together; every other pairing is allowed."""
    if method == "cash" and channel not in (None, "cash"):
        raise ValueError("A cash payment must use the Cash channel.")
    if channel == "cash" and method != "cash":
        raise ValueError("The Cash channel needs the cash method.")


class PaymentCreate(BaseModel):
    method: Literal["cash", "upi", "card", "other"]
    # Where the money was received. Required for a payment recorded by hand.
    channel: ManualChannel
    amount_paise: int = Field(gt=0)
    received_at: datetime | None = None
    note: str | None = None

    @model_validator(mode="after")
    def _method_matches_channel(self) -> PaymentCreate:
        check_cash_pairing(self.method, self.channel)
        return self


class PaymentRead(BaseModel):
    id: int
    booking_id: int
    method: str
    channel: str | None = None  # where it was received; None for older payments
    amount_paise: int  # negative for a Reversing_Entry
    received_at: datetime
    recorded_by_user_id: int | None
    provider: str | None
    provider_account: str | None = None  # which payment account took an online payment
    provider_ref: str | None
    note: str | None
    reverses_payment_id: int | None  # set on a Reversing_Entry -> original id
    is_voided: bool  # derived: True when some row reverses this one
    voided_by_payment_id: int | None  # derived: the Reversing_Entry's id, if any


class PaymentVoidRequest(BaseModel):
    """Body for the void endpoint; a blank/missing reason -> 422."""

    reason: str = Field(min_length=1)


class DerivedAmounts(BaseModel):
    total_paise: int
    amount_paid_paise: int
    amount_due_paise: int  # may be negative = overpaid
    is_paid: bool
