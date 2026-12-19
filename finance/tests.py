import json
from io import BytesIO
from decimal import Decimal
from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core import mail
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.formats import date_format
from django.utils import timezone
from django.utils.translation import override
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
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
        self.assertContains(response, "Every money story starts somewhere.")
        self.assertContains(response, "$0.00")

    def test_language_can_be_switched_and_persists_across_pages(self):
        response = self.client.post(
            reverse("set_language"),
            {"language": "sw", "next": "/budgets/"},
        )

        self.assertRedirects(response, "/budgets/")
        response = self.client.get("/budgets/")

        self.assertIn('lang="sw"', response.content.decode())
        self.assertContains(response, "Bajeti")
        self.assertContains(response, "Chagua aina ya matumizi")

    def test_language_can_be_selected_before_signing_in(self):
        self.client.logout()
        response = self.client.post(
            reverse("set_language"),
            {"language": "sw", "next": reverse("finance:login")},
        )

        self.assertRedirects(response, reverse("finance:login"))
        response = self.client.get(reverse("finance:login"))

        self.assertIn('lang="sw"', response.content.decode())
        self.assertContains(response, "Karibu tena")

    def test_date_formats_follow_kenyan_english_and_kiswahili_locales(self):
        sample_date = datetime(2026, 12, 19).date()

        with override("en-KE"):
            self.assertEqual(date_format(sample_date, "DATE_FORMAT"), "19 Dec 2026")
            self.assertEqual(date_format(sample_date, "SHORT_DATE_FORMAT"), "19/12/2026")

        with override("sw"):
            self.assertEqual(date_format(sample_date, "DATE_FORMAT"), "19 Dis 2026")
            self.assertEqual(date_format(sample_date, "SHORT_DATE_FORMAT"), "19/12/2026")

    def test_account_can_be_edited_and_deleted(self):
        account = Account.objects.create(
            owner=self.user,
            name="Checking",
            kind=Account.Kind.BANK,
            opening_balance=Decimal("100.00"),
            currency="USD",
        )
        response = self.client.post(
            "/",
            {
                "action": "account",
                "item_id": account.pk,
                "name": "Main checking",
                "kind": Account.Kind.BANK,
                "opening_balance": "250.00",
                "currency": "USD",
            },
        )
        self.assertRedirects(response, "/")
        account.refresh_from_db()
        self.assertEqual(account.name, "Main checking")
        self.assertEqual(account.opening_balance, Decimal("250.00"))

        response = self.client.post(
            "/",
            {"action": "delete_account", "item_id": account.pk},
        )
        self.assertRedirects(response, "/")
        self.assertFalse(Account.objects.filter(pk=account.pk).exists())

    def test_budget_can_be_edited(self):
        budget = Budget.objects.create(
            owner=self.user,
            category="Food",
            monthly_limit=Decimal("300.00"),
        )
        response = self.client.post(
            "/budgets/",
            {
                "action": "budget",
                "item_id": budget.pk,
                "category": "Food",
                "monthly_limit": "450.00",
            },
        )
        self.assertRedirects(response, "/budgets/")
        budget.refresh_from_db()
        self.assertEqual(budget.monthly_limit, Decimal("450.00"))

    def test_account_settings_can_change_password(self):
        response = self.client.post(
            "/settings/",
            {
                "action": "change_password",
                "old_password": "test-password-12345",
                "new_password1": "N!ewLedgerly2026",
                "new_password2": "N!ewLedgerly2026",
            },
        )
        self.assertRedirects(response, "/settings/")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("N!ewLedgerly2026"))

    def test_password_reset_request_and_confirm_work(self):
        self.user.email = "ledgerly-reset@example.com"
        self.user.save(update_fields=["email"])

        response = self.client.post(
            reverse("finance:password_reset"),
            {"email": self.user.email},
        )
        self.assertRedirects(response, reverse("finance:password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("reset", mail.outbox[0].subject.lower())

        uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        token = default_token_generator.make_token(self.user)
        confirm_url = reverse(
            "finance:password_reset_confirm",
            kwargs={"uidb64": uid, "token": token},
        )
        response = self.client.get(confirm_url)
        self.assertEqual(response.status_code, 302)
        set_password_url = response.url

        response = self.client.post(
            set_password_url,
            {
                "new_password1": "A7!qW#9mK2$vL5@nX",
                "new_password2": "A7!qW#9mK2$vL5@nX",
            },
        )
        self.assertRedirects(response, reverse("finance:password_reset_complete"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("A7!qW#9mK2$vL5@nX"))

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
            "/budgets/": ("Budgets", "A little plan for each category"),
            "/savings-goals/": ("Savings goals", "Look how far you’ve come"),
            "/reports/": ("Insights", "Cash flow"),
            "/backups/": ("Backups", "A complete backup"),
            "/notifications/": ("Reminders", "You’re all caught up"),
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
        self.assertContains(response, "A couple of details need your attention.")

    def test_duplicate_budget_category_is_rejected(self):
        Budget.objects.create(owner=self.user, category="Food", monthly_limit=Decimal("300.00"))

        response = self.client.post(
            "/budgets/",
            {"action": "budget", "category": "Food", "monthly_limit": "400.00"},
        )

        self.assertEqual(Budget.objects.count(), 1)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A couple of details need your attention.")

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
        self.assertContains(backup_page, "Restore from a JSON backup")
        self.assertContains(backup_page, "Restore backup")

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

    def test_year_chart_aggregates_transactions_in_one_query(self):
        today = timezone.localdate()
        Transaction.objects.create(
            owner=self.user,
            description="January income",
            amount=Decimal("100.00"),
            kind=Transaction.Kind.INCOME,
            category="Salary",
            date=datetime(today.year, 1, 2).date(),
        )
        Transaction.objects.create(
            owner=self.user,
            description="January expense",
            amount=Decimal("25.00"),
            kind=Transaction.Kind.EXPENSE,
            category="Food",
            date=datetime(today.year, 1, 1).date(),
        )

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(
                "/", {"period": "year", "period_date": today.isoformat()}
            )

        chart_queries = [
            query["sql"]
            for query in queries
            if 'SELECT "finance_transaction"."date" AS "date"' in query["sql"]
            and "GROUP BY 1" in query["sql"]
        ]
        self.assertEqual(len(chart_queries), 1)
        january = response.context["month_series"][0]
        self.assertEqual(january["income"], Decimal("100.00"))
        self.assertEqual(january["expenses"], Decimal("25.00"))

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

    def test_notifications_page_shows_due_soon_reminder(self):
        RecurringPayment.objects.create(
            owner=self.user,
            name="Internet",
            amount=Decimal("50.00"),
            frequency=RecurringPayment.Frequency.MONTHLY,
            next_date=timezone.localdate() + timedelta(days=5),
            kind=Transaction.Kind.EXPENSE,
            category="Utilities",
        )

        dashboard = self.client.get("/")
        response = self.client.get("/notifications/")

        self.assertNotContains(dashboard, "Internet is due")
        self.assertContains(response, "Internet is due")

    def test_savings_plan_reminder_tracks_monthly_contributions(self):
        goal = SavingsGoal.objects.create(
            owner=self.user,
            name="Emergency fund",
            target=Decimal("1000.00"),
            saved=Decimal("0.00"),
            duration_months=10,
            monthly_contribution=Decimal("100.00"),
        )
        source = Account.objects.create(owner=self.user, name="Checking")
        destination = Account.objects.create(owner=self.user, name="Savings")
        today = timezone.localdate()
        Transfer.objects.create(
            owner=self.user,
            source=source,
            destination=destination,
            savings_goal=goal,
            amount=Decimal("25.00"),
            date=today,
        )

        response = self.client.get("/notifications/")

        reminder = "Emergency fund: your monthly savings plan is waiting for you."
        self.assertContains(response, reminder)
        self.assertContains(response, "$25.00 of $100.00 added")
        self.assertContains(response, "$75.00 to go")

        Transfer.objects.create(
            owner=self.user,
            source=source,
            destination=destination,
            savings_goal=goal,
            amount=Decimal("75.00"),
            date=today,
        )
        response = self.client.get("/notifications/")
        self.assertNotContains(response, reminder)

    def test_savings_goal_form_saves_duration_and_monthly_plan(self):
        response = self.client.post(
            "/savings-goals/",
            {
                "action": "goal",
                "name": "Travel fund",
                "target": "1200.00",
                "saved": "100.00",
                "duration_months": "12",
                "monthly_contribution": "100.00",
            },
        )

        self.assertRedirects(response, "/savings-goals/")
        goal = SavingsGoal.objects.get(name="Travel fund")
        self.assertEqual(goal.duration_months, 12)
        self.assertEqual(goal.monthly_contribution, Decimal("100.00"))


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
