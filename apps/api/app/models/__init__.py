"""SQLAlchemy ORM models.

Importing every model here ensures Base.metadata is fully populated for Alembic
autogenerate and for the test harness.
"""

from app.models.advance_rule import AdvanceRule
from app.models.booking import Booking
from app.models.booking_event import BookingEvent
from app.models.booking_item import BookingItem
from app.models.cake import Cake
from app.models.combo_item import ComboItem
from app.models.contact_lead import ContactLead
from app.models.coupon import Coupon
from app.models.coupon_redemption import CouponRedemption
from app.models.lead import EnquiryCode, Lead, LeadActivity
from app.models.location import Location
from app.models.location_disallowed_time import LocationDisallowedTime
from app.models.meta_event import MetaContext, MetaEvent
from app.models.meta_settings import MetaSettings
from app.models.occasion import Occasion
from app.models.payment import Payment
from app.models.payment_order import PaymentOrder, PaymentWebhookEvent
from app.models.plan import Plan, PlanGalleryImage
from app.models.plan_pricing import PlanPricing
from app.models.slot import Slot
from app.models.special_decor_item import SpecialDecorItem
from app.models.user import User
from app.models.user_role import UserRole

__all__ = [
    "AdvanceRule",
    "Booking",
    "BookingEvent",
    "BookingItem",
    "Cake",
    "ComboItem",
    "ContactLead",
    "Coupon",
    "CouponRedemption",
    "EnquiryCode",
    "Lead",
    "LeadActivity",
    "Location",
    "LocationDisallowedTime",
    "MetaContext",
    "MetaEvent",
    "MetaSettings",
    "Occasion",
    "Payment",
    "PaymentOrder",
    "PaymentWebhookEvent",
    "Plan",
    "PlanGalleryImage",
    "PlanPricing",
    "Slot",
    "SpecialDecorItem",
    "User",
    "UserRole",
]
