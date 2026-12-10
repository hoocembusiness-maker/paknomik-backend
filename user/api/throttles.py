"""Scoped throttles for auth, guest orders, availability and Pakmedia."""

import hashlib

from rest_framework.throttling import SimpleRateThrottle


class IpThrottle(SimpleRateThrottle):
    """Throttle every request (guest or not) by client IP."""

    def get_cache_key(self, request, view):
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }


class LoginThrottle(IpThrottle):
    scope = "login"


class RegisterThrottle(IpThrottle):
    scope = "register"


class ResendVerificationThrottle(IpThrottle):
    scope = "resend_verification"


class AvailabilityThrottle(IpThrottle):
    scope = "availability"


class GuestOrderIpThrottle(SimpleRateThrottle):
    """Guests only: authenticated buyers are not limited here."""

    scope = "guest_order_ip"

    def get_cache_key(self, request, view):
        if request.user and request.user.is_authenticated:
            return None
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }


class GuestOrderPhoneThrottle(SimpleRateThrottle):
    """Guests only: limit by the phone number given in the order."""

    scope = "guest_order_phone"

    def get_cache_key(self, request, view):
        if request.user and request.user.is_authenticated:
            return None
        phone = "".join(ch for ch in str(request.data.get("guestPhone") or "") if ch.isdigit())
        if not phone:
            return None
        digest = hashlib.sha256(phone.encode("utf-8")).hexdigest()
        return self.cache_format % {"scope": self.scope, "ident": digest}


class PakmediaFeedThrottle(IpThrottle):
    scope = "pakmedia_feed"


class PakmediaPostThrottle(SimpleRateThrottle):
    scope = "pakmedia_post"

    def get_cache_key(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return None
        return self.cache_format % {"scope": self.scope, "ident": request.user.pk}


class PakmediaReplyThrottle(SimpleRateThrottle):
    scope = "pakmedia_reply"

    def get_cache_key(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return None
        return self.cache_format % {"scope": self.scope, "ident": request.user.pk}
