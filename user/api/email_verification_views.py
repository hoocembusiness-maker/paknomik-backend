"""API views for confirming an email address and requesting a new link."""

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from user.api.throttles import ResendVerificationThrottle
from user.email_verification import (
    GENERIC_RESEND_MESSAGE,
    INVALID_LINK_MESSAGE,
    mark_verified,
    resolve_user,
    send_verification_email,
)

User = get_user_model()


class VerifyEmailView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def _verify(self, token):
        user = resolve_user(token)
        if user is None:
            return Response(
                {'verified': False, 'error': INVALID_LINK_MESSAGE},
                status=status.HTTP_400_BAD_REQUEST,
            )
        mark_verified(user)
        return Response({'verified': True})

    def get(self, request, token):
        return self._verify(token)

    def post(self, request, token):
        return self._verify(token)


class ResendVerificationView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ResendVerificationThrottle]

    def post(self, request):
        email = str(request.data.get('email') or '').strip().lower()
        user = User.objects.filter(email__iexact=email, email_verified=False, is_active=True).first()
        if user is not None:
            send_verification_email(user)
        return Response({'success': True, 'message': GENERIC_RESEND_MESSAGE})
