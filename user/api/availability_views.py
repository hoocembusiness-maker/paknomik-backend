"""Supplier presence: public availability read, authenticated supplier heartbeat."""

from rest_framework import status
from django.shortcuts import get_object_or_404
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from user.api.throttles import AvailabilityThrottle
from user.availability import get_supplier_availability, record_supplier_heartbeat
from user.models import Supplier


class SupplierAvailabilityView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [AvailabilityThrottle]

    def get(self, request, pk):
        supplier = get_object_or_404(Supplier, pk=pk, is_active=True, is_ghost=False)
        payload = get_supplier_availability(supplier)
        return Response({
            key: payload[key]
            for key in ('status', 'label_key', 'next_change_at', 'return_date', 'timezone')
        })


class SupplierAvailabilityHeartbeatView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not request.user.supplier_id:
            return Response(
                {'error': 'Supplier account required'},
                status=status.HTTP_403_FORBIDDEN,
            )
        record_supplier_heartbeat(request.user.supplier_id)
        return Response(status=status.HTTP_204_NO_CONTENT)
