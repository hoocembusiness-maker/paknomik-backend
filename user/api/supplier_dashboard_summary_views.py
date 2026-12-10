"""Supplier-owned, read-only dashboard summary endpoint."""

from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from user.reporting_period import resolve_report_period
from user.supplier_dashboard_summary import build_supplier_dashboard_summary


class SupplierDashboardSummaryView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not request.user.supplier_id:
            return Response({"error": "Supplier account required"}, status=403)
        raw_subcategory = request.query_params.get("subcategory")
        subcategory_id = int(raw_subcategory) if str(raw_subcategory or "").isdigit() else None
        payload = build_supplier_dashboard_summary(
            request.user.supplier,
            resolve_report_period(request.query_params),
            subcategory_id=subcategory_id,
        )
        return Response(payload)