"""Parity and access tests for the supplier dashboard summary endpoint."""

from rest_framework.test import APIClient
from django.test import TestCase

from user.models import Supplier, User


class SupplierDashboardSummaryTests(TestCase):
    def setUp(self):
        self.supplier = Supplier.objects.create(
            company_name="Summary Supplier",
            email="summary-supplier@example.com",
        )
        self.user = User.objects.create_user(
            username="summary_supplier",
            email="summary-user@example.com",
            password="test-pass-123",
        )
        self.user.supplier = self.supplier
        self.user.save(update_fields=["supplier"])
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_summary_totals_match_the_full_dashboard(self):
        params = {"period": "7d"}
        full = self.client.get("/api/supplier/dashboard/", params)
        summary = self.client.get("/api/supplier/dashboard/summary/", params)
        self.assertEqual(full.status_code, 200)
        self.assertEqual(summary.status_code, 200)
        full_visibility = {item["key"]: item for item in full.data["visibility"]}
        full_activity = {item["key"]: item for item in full.data["activity"]}
        metrics = summary.data["metrics"]
        for summary_key, dashboard_key in (
            ("searchAppearances", "search_appearances"),
            ("allVisits", "all_visits"),
            ("interactions", "interactions"),
        ):
            self.assertEqual(metrics[summary_key]["total"], int(full_visibility[dashboard_key]["value"]))
            self.assertEqual(metrics[summary_key]["changePct"], full_visibility[dashboard_key]["change"])
        self.assertEqual(metrics["score"]["total"], int(full_activity["score"]["value"]))
        self.assertEqual(metrics["score"]["rank"], full_activity["rank"]["value"])

    def test_supplier_query_parameter_cannot_read_another_supplier(self):
        other = Supplier.objects.create(company_name="Other Supplier", email="other-summary@example.com")
        response = self.client.get("/api/supplier/dashboard/summary/", {"supplier": other.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["companyName"], self.supplier.company_name)

    def test_non_supplier_account_is_forbidden(self):
        buyer = User.objects.create_user(
            username="summary_buyer",
            email="summary-buyer@example.com",
            password="test-pass-123",
        )
        self.client.force_authenticate(buyer)
        response = self.client.get("/api/supplier/dashboard/summary/")
        self.assertEqual(response.status_code, 403)