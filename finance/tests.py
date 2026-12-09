import json
from io import BytesIO
from decimal import Decimal
from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from openpyxl import load_workbook
from unittest.mock import patch

from .currency import MANUAL_RATES, get_exchange_rates
from .models import (
    Account,
    AuditLog,
    Budget,
    NetWorthSnapshot,
    PlannedTransaction,
    RecurringPayment,
    SavingsGoal,
    Transaction,
    Transfer,
)


TEST_RATES = {
    "USD": Decimal("1"),
    "EUR": Decimal("0.86"),
    "GBP": Decimal("0.75"),
    "CAD": Decimal("1.40"),
    "AUD": Decimal("1.53"),
    "INR": Decimal("89"),
    "KES": Decimal("129"),
}


class DashboardTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="ledgerly-test", password="test-password-12345")
        self.client.force_login(self.user)
        fx_patcher = patch(
            "finance.views.get_exchange_rates",
            return_value=(TEST_RATES, "Test rates", timezone.localdate()),
        )
        fx_patcher.start()
        self.addCleanup(fx_patcher.stop)

    def test_dashboard_renders_empty_state(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No transactions yet")
        self.assertContains(response, "$0.00")

    def test_transaction_change_appears_in_audit_log(self):
        today = timezone.localdate()
        response = self.client.post(
            "/transactions/",
            {
                "action": "transaction",
                "description": "SALARY",
                "amount": "27000.00",
                "kind": "income",
                "category": "Salary",
                "date": today.isoformat(),
                "currency": "KES",
            },
        )
        self.assertRedirects(response, "/transactions/")

        log = AuditLog.objects.filter(owner=self.user, object_type="Transaction").first()
        self.assertIsNotNone(log)
        self.assertEqual(log.action, AuditLog.Action.CREATE)

        response = self.client.get("/activity/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "SALARY")
        self.assertContains(response, "Recent activity")
        self.assertContains(response, "added income")
        self.assertContains(response, "Amount:")
        self.assertContains(response, "KES 27,000")
        self.assertContains(response, "Salary")
        self.assertContains(response, "Not assigned")
        self.assertNotContains(response, "209.30")
        self.assertNotContains(response, "Exchange_Rate")
        self.assertNotContains(response, "Original_Amount")

    def test_finance_sections_have_separate_pages(self):
        pages = {
            "/": ("Overview", "Financial position"),
            "/transactions/": ("Transactions", "All transactions"),
            "/budgets/": ("Budgets", "Budget categories"),
            "/savings-goals/": ("Savings goals", "Goal progress"),
            "/reports/": ("Reports", "Cash flow"),
            "/backups/": ("Backups", "JSON backup and restore"),
        }

        for path, (title, heading) in pages.items():
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, title)
                self.assertContains(response, heading)

    def test_transactions_page_defaults_to_all_history(self):
        old_date = timezone.localdate().replace(year=timezone.localdate().year - 1)
        Transaction.objects.create(
            owner=self.user,
            description="Older transaction",
            amount=Decimal("12.00"),
            kind=Transaction.Kind.EXPENSE,
            category="Other",
            date=old_date,
        )

        response = self.client.get("/transactions/")

        self.assertEqual(response.context["period"], "all")
        self.assertContains(response, "Older transaction")

    def test_kenyan_shilling_currency_can_be_selected(self):
        response = self.client.post("/", {"action": "set_currency", "currency": "KES"})

        self.assertRedirects(response, "/")
        self.assertEqual(self.client.session["currency"], "KES")
        response = self.client.get("/")
        self.assertContains(response, "KES KSh")
        self.assertContains(response, "KSh0.00")

    def test_selected_currency_converts_saved_and_displayed_amounts(self):
        today = timezone.localdate()
        self.client.post("/", {"action": "set_currency", "currency": "KES"})
        self.client.post(
            "/transactions/",
            {
                "action": "transaction",
                "description": "Groceries",
                "amount": "1290.00",
                "kind": "expense",
                "category": "Food",
                "date": today.isoformat(),
            },
        )
        self.client.post(
            "/transactions/",
            {
                "action": "transaction",
                "description": "Pay",
                "amount": "2580.00",
                "kind": "income",
                "category": "Salary",
                "date": today.isoformat(),
            },
        )
        self.client.post("/budgets/", {"action": "budget", "category": "Food", "monthly_limit": "12900"})
        self.client.post(
            "/savings-goals/",
            {"action": "goal", "name": "Emergency fund", "target": "129000", "saved": "25800"},
        )
        self.client.post(
            "/",
            {
                "action": "recurring",
                "name": "Internet",
                "amount": "645",
                "frequency": "monthly",
                "next_date": today.isoformat(),
                "kind": "expense",
                "category": "Other",
            },
        )
        goal = SavingsGoal.objects.get()
        source = Account.objects.create(owner=self.user, name="Checking")
        destination = Account.objects.create(owner=self.user, name="Savings")
        self.client.post(
            "/savings-goals/",
            {
                "action": "add_savings",
                "goal_id": goal.pk,
                "source": source.pk,
                "destination": destination.pk,
                "amount": "1290",
                "date": today.isoformat(),
                "currency": "KES",
            },
        )

        transaction_response = self.client.get("/transactions/")
        budget_response = self.client.get("/budgets/")
        goal_response = self.client.get("/savings-goals/")
        response = self.client.get("/")

        self.assertEqual(
            list(Transaction.objects.order_by("kind").values_list("amount", flat=True)),
            [Decimal("10.00"), Decimal("20.00")],
        )
        self.assertEqual(Budget.objects.get().monthly_limit, Decimal("100.00"))
        self.assertEqual(SavingsGoal.objects.get().target, Decimal("1000.00"))
        self.assertEqual(SavingsGoal.objects.get().saved, Decimal("210.00"))
        self.assertEqual(RecurringPayment.objects.get().amount, Decimal("5.00"))
        self.assertContains(transaction_response, "KSh1,290.00")
        self.assertContains(transaction_response, "KSh2,580.00")
        self.assertContains(budget_response, "KSh12,900.00")
        self.assertContains(goal_response, "KSh27,090.00")
        self.assertContains(goal_response, "KSh129,000.00")
        self.assertContains(response, "KSh645.00")

    def test_transaction_updates_monthly_summary(self):
        today = timezone.localdate()
        self.client.post(
            "/transactions/",
            {
                "action": "transaction",
                "description": "Monthly pay",
                "amount": "2500.00",
                "kind": "income",
                "category": "Salary",
                "date": today.isoformat(),
            },
        )
        self.client.post(
            "/transactions/",
            {
                "action": "transaction",
                "description": "Groceries",
                "amount": "42.50",
                "kind": "expense",
                "category": "Food",
                "date": today.isoformat(),
            },
        )

        response = self.client.get("/")

        self.assertEqual(Transaction.objects.count(), 2)
        self.assertContains(response, "$2,457.50")
        self.assertContains(response, "$2,500.00")
        self.assertContains(response, "$42.50")

    def test_budget_goal_and_recurring_item_are_persisted(self):
        today = timezone.localdate()
        self.client.post("/budgets/", {"action": "budget", "category": "Food", "monthly_limit": "300.00"})
        self.client.post("/savings-goals/", {"action": "goal", "name": "Rainy day", "target": "1000", "saved": "125"})
        self.client.post(
            "/",
            {
                "action": "recurring",
                "name": "Internet",
                "amount": "59.99",
                "frequency": "monthly",
                "next_date": today.isoformat(),
                "kind": "expense",
                "category": "Other",
            },
        )

        response = self.client.get("/")
        goals_response = self.client.get("/savings-goals/")

        self.assertEqual(Budget.objects.get().monthly_limit, Decimal("300.00"))
        self.assertEqual(SavingsGoal.objects.get().saved, Decimal("125.00"))
        self.assertEqual(RecurringPayment.objects.get().name, "Internet")
        self.assertContains(goals_response, "Rainy day")
        self.assertContains(response, "Internet")

    def test_invalid_transaction_is_not_saved(self):
        response = self.client.post(
            "/transactions/",
            {
                "action": "transaction",
                "description": "Invalid expense",
                "amount": "-10.00",
                "kind": "expense",
                "category": "Food",
                "date": timezone.localdate().isoformat(),
            },
        )

        self.assertEqual(Transaction.objects.count(), 0)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Please correct the highlighted fields.")

    def test_duplicate_budget_category_is_rejected(self):
        Budget.objects.create(owner=self.user, category="Food", monthly_limit=Decimal("300.00"))

        response = self.client.post(
            "/budgets/",
            {"action": "budget", "category": "Food", "monthly_limit": "400.00"},
        )

        self.assertEqual(Budget.objects.count(), 1)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Please correct the highlighted fields.")

    def test_savings_contribution_increases_goal_progress(self):
        goal = SavingsGoal.objects.create(
            owner=self.user,
            name="Emergency fund",
            target=Decimal("1000.00"),
            saved=Decimal("125.00"),
        )
        source = Account.objects.create(owner=self.user, name="Checking")
        destination = Account.objects.create(owner=self.user, name="Savings")
        Budget.objects.create(owner=self.user, category="Food", monthly_limit=Decimal("100.00"))

        response = self.client.post(
            "/savings-goals/",
            {
                "action": "add_savings",
                "goal_id": goal.pk,
                "source": source.pk,
                "destination": destination.pk,
                "amount": "25.00",
                "date": timezone.localdate().isoformat(),
                "currency": "USD",
            },
        )

        goal.refresh_from_db()
        self.assertEqual(goal.saved, Decimal("150.00"))
        self.assertRedirects(response, "/savings-goals/")
        contribution = Transfer.objects.get(savings_goal=goal)
        self.assertEqual(contribution.amount, Decimal("25.00"))
        dashboard = self.client.get("/")
        self.assertEqual(dashboard.context["budget_items"][0]["spent"], Decimal("0.00"))
        self.assertEqual(
            {account.name: account.balance for account in dashboard.context["accounts"]},
            {"Checking": Decimal("-25.00"), "Savings": Decimal("25.00")},
        )

    def test_expense_transaction_reduces_budget_remaining(self):
        Budget.objects.create(owner=self.user, category="Food", monthly_limit=Decimal("100.00"))
        self.client.post(
            "/transactions/",
            {
                "action": "transaction",
                "description": "Groceries",
                "amount": "30.00",
                "kind": "expense",
                "category": "Food",
                "date": timezone.localdate().isoformat(),
            },
        )

        response = self.client.get("/")

        self.assertEqual(response.context["budget_items"][0]["spent"], Decimal("30.00"))
        self.assertEqual(response.context["budget_items"][0]["remaining"], Decimal("70.00"))

    def test_editing_transaction_without_changing_currency_preserves_historical_rate(self):
        today = timezone.localdate()
        transaction = Transaction.objects.create(
            owner=self.user,
            description="Imported purchase",
            amount=Decimal("10.00"),
            original_amount=Decimal("1290.00"),
            exchange_rate=Decimal("0.0077519380"),
            currency="KES",
            kind=Transaction.Kind.EXPENSE,
            category="Food",
            date=today,
        )

        response = self.client.post(
            "/",
            {
                "action": "transaction",
                "item_id": transaction.pk,
                "description": "Updated purchase",
                "amount": "1290.00",
                "kind": "expense",
                "category": "Food",
                "date": today.isoformat(),
                "currency": "KES",
            },
        )

        self.assertRedirects(response, "/")
        transaction.refresh_from_db()
        self.assertEqual(transaction.description, "Updated purchase")
        self.assertEqual(transaction.amount, Decimal("10.00"))
        self.assertEqual(transaction.exchange_rate, Decimal("0.0077519380"))

    def test_backup_export_and_restore_round_trip(self):
        account = Account.objects.create(
            owner=self.user,
            name="Everyday",
            kind=Account.Kind.BANK,
            opening_balance=Decimal("500.00"),
            currency="USD",
        )
        savings_account = Account.objects.create(
            owner=self.user,
            name="Emergency savings",
            kind=Account.Kind.BANK,
            opening_balance=Decimal("0.00"),
            currency="USD",
        )
        goal = SavingsGoal.objects.create(
            owner=self.user,
            name="Emergency fund",
            target=Decimal("1000.00"),
            saved=Decimal("100.00"),
        )
        Transfer.objects.create(
            owner=self.user,
            source=account,
            destination=savings_account,
            amount=Decimal("20.00"),
            original_amount=Decimal("20.00"),
            currency="USD",
            exchange_rate=Decimal("1"),
            date=timezone.localdate(),
            savings_goal=goal,
        )
        Transaction.objects.create(
            owner=self.user,
            account=account,
            description="Rent",
            amount=Decimal("100.00"),
            original_amount=Decimal("12900.00"),
            exchange_rate=Decimal("0.0077519380"),
            currency="KES",
            kind=Transaction.Kind.EXPENSE,
            category="Housing",
            date=timezone.localdate(),
        )
        exported = self.client.get("/backup/export.json")
        self.assertEqual(exported.status_code, 200)
        backup = json.loads(exported.content)

        upload = SimpleUploadedFile(
            "ledgerly-backup.json",
            exported.content,
            content_type="application/json",
        )
        response = self.client.post(
            "/",
            {"action": "restore_backup", "confirm_replace": "yes", "file": upload},
        )

        self.assertRedirects(response, "/")
        self.assertEqual(Account.objects.filter(owner=self.user).count(), 2)
        restored = Transaction.objects.get(owner=self.user)
        self.assertEqual(restored.description, "Rent")
        self.assertEqual(restored.original_amount, Decimal("12900.00"))
        self.assertEqual(restored.account.name, "Everyday")
        self.assertEqual(Transfer.objects.get(owner=self.user).savings_goal.name, "Emergency fund")
        self.assertEqual(backup["format"], "ledgerly-backup")

    def test_excel_export_includes_user_data_and_keeps_formula_like_text_literal(self):
        account = Account.objects.create(owner=self.user, name="Everyday")
        Transaction.objects.create(
            owner=self.user,
            account=account,
            description="=1+1",
            amount=Decimal("25.50"),
            original_amount=Decimal("25.50"),
            kind=Transaction.Kind.EXPENSE,
            category="Food",
            date=timezone.localdate(),
        )
        other_user = get_user_model().objects.create_user(username="other-ledgerly-user")
        Transaction.objects.create(
            owner=other_user,
            description="Private transaction",
            amount=Decimal("99.00"),
            kind=Transaction.Kind.EXPENSE,
            category="Other",
            date=timezone.localdate(),
        )

        response = self.client.get("/export/excel/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        workbook = load_workbook(BytesIO(response.content), data_only=False)
        self.assertEqual(
            workbook.sheetnames,
            [
                "Summary", "Accounts", "Transactions", "Transfers", "Budgets",
                "Savings Goals", "Recurring Items", "Planned Transactions",
                "Net Worth History",
            ],
        )
        description = workbook["Transactions"]["C2"]
        self.assertEqual(description.value, "=1+1")
        self.assertEqual(description.data_type, "s")
        self.assertEqual(workbook["Transactions"]["G2"].value, Decimal("25.50"))
        self.assertNotIn(
            "Private transaction",
            [cell.value for row in workbook["Transactions"].iter_rows() for cell in row],
        )

    def test_pdf_export_returns_pdf_and_backup_page_keeps_json_restore(self):
        account = Account.objects.create(owner=self.user, name="Everyday")
        Transaction.objects.create(
            owner=self.user,
            account=account,
            description="Rent <June>",
            amount=Decimal("125.00"),
            kind=Transaction.Kind.EXPENSE,
            category="Housing",
            date=timezone.localdate(),
        )

        response = self.client.get("/export/pdf/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn('filename="ledgerly-finances.pdf"', response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"%PDF-"))

        backup_page = self.client.get("/backups/")
        self.assertContains(backup_page, "Download PDF")
        self.assertContains(backup_page, "Download Excel")
        self.assertContains(backup_page, "Download JSON backup")
        self.assertContains(backup_page, "Restore JSON backup")

    def test_invalid_backup_record_does_not_replace_existing_data(self):
        Account.objects.create(owner=self.user, name="Keep this", kind=Account.Kind.BANK)
        payload = {
            "format": "ledgerly-backup",
            "version": 1,
            "accounts": [],
            "transactions": ["not an object"],
            "transfers": [],
            "budgets": [],
            "goals": [],
            "recurring_items": [],
            "planned_transactions": [],
            "net_worth_snapshots": [],
        }
        upload = SimpleUploadedFile(
            "invalid.json",
            json.dumps(payload).encode(),
            content_type="application/json",
        )

        response = self.client.post(
            "/",
            {"action": "restore_backup", "confirm_replace": "yes", "file": upload},
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(Account.objects.filter(owner=self.user, name="Keep this").exists())

    def test_budget_rolls_over_positive_unspent_amount(self):
        today = timezone.localdate()
        previous_month = today.replace(day=1) - timedelta(days=1)
        month_start = previous_month.replace(day=1)
        budget = Budget.objects.create(
            owner=self.user,
            category="Food",
            monthly_limit=Decimal("100.00"),
        )
        Budget.objects.filter(pk=budget.pk).update(
            created_at=timezone.make_aware(datetime.combine(month_start, datetime.min.time()))
        )
        Transaction.objects.create(
            owner=self.user,
            description="Groceries",
            amount=Decimal("60.00"),
            kind=Transaction.Kind.EXPENSE,
            category="Food",
            date=month_start,
        )

        response = self.client.get("/")

        self.assertEqual(response.context["budget_items"][0]["rollover"], Decimal("40.00"))
        self.assertEqual(response.context["budget_items"][0]["available"], Decimal("140.00"))

    def test_dashboard_records_one_net_worth_snapshot_per_day(self):
        self.client.get("/")
        self.client.get("/")

        self.assertEqual(NetWorthSnapshot.objects.filter(owner=self.user).count(), 1)

    def test_planned_transaction_is_included_in_30_day_projection(self):
        PlannedTransaction.objects.create(
            owner=self.user,
            description="Insurance",
            amount=Decimal("75.00"),
            kind=Transaction.Kind.EXPENSE,
            category="Other",
            date=timezone.localdate() + timedelta(days=5),
        )

        response = self.client.get("/")

        self.assertEqual(response.context["projected_30_day_net"], Decimal("-75.00"))

    def test_dashboard_shows_due_soon_reminder(self):
        RecurringPayment.objects.create(
            owner=self.user,
            name="Internet",
            amount=Decimal("50.00"),
            frequency=RecurringPayment.Frequency.MONTHLY,
            next_date=timezone.localdate() + timedelta(days=5),
            kind=Transaction.Kind.EXPENSE,
            category="Utilities",
        )

        response = self.client.get("/")

        self.assertContains(response, "Internet is due")
        self.assertTrue(any("Internet is due" in item["message"] for item in response.context["reminders"]))


class CurrencyServiceTests(TestCase):
    @patch(
        "finance.currency._fetch_live_rates",
        return_value=(
            {"USD": Decimal("1"), "EUR": Decimal("0.9")},
            timezone.localdate(),
        ),
    )
    def test_kes_uses_manual_fallback_when_live_service_omits_it(self, _fetch):
        rates, source, _ = get_exchange_rates()

        self.assertEqual(rates["KES"], MANUAL_RATES["KES"])
        self.assertIn("KES manual", source)
