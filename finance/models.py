from django.core.validators import MinValueValidator
from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


CATEGORY_CHOICES = [
    ("Food", _("Food")),
    ("Housing", _("Housing")),
    ("Transport", _("Transport")),
    ("Utilities", _("Utilities")),
    ("Health", _("Health")),
    ("Shopping", _("Shopping")),
    ("Entertainment", _("Entertainment")),
    ("Salary", _("Salary")),
    ("Miscellaneous", _("Miscellaneous")),
    ("Other", _("Other")),
]

EXPENSE_CATEGORY_CHOICES = [
    choice for choice in CATEGORY_CHOICES if choice[0] != "Salary"
]

CURRENCY_CHOICES = [
    ("USD", "USD $"),
    ("EUR", "EUR €"),
    ("GBP", "GBP £"),
    ("CAD", "CAD CA$"),
    ("AUD", "AUD A$"),
    ("INR", "INR ₹"),
    ("KES", "KES KSh"),
]


class Transaction(models.Model):
    class Kind(models.TextChoices):
        EXPENSE = "expense", _("Expense")
        INCOME = "income", _("Income")

    description = models.CharField(max_length=60)
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    kind = models.CharField(max_length=7, choices=Kind.choices)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)
    account = models.ForeignKey("Account", null=True, blank=True, on_delete=models.SET_NULL, related_name="transactions")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE, related_name="finance_transactions")
    currency = models.CharField(max_length=3, choices=CURRENCY_CHOICES, default="USD")
    original_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    exchange_rate = models.DecimalField(max_digits=18, decimal_places=10, default=1)

    class Meta:
        ordering = ["-date", "-created_at"]

    def __str__(self):
        return f"{self.description} ({self.amount})"


class Account(models.Model):
    class Kind(models.TextChoices):
        CASH = "cash", _("Cash")
        BANK = "bank", _("Bank account")
        CARD = "card", _("Credit card")
        LOAN = "loan", _("Loan")
        ASSET = "asset", _("Other asset")
        INVESTMENT = "investment", _("Investment account")
        OTHER = "other", _("Other")

    name = models.CharField(max_length=50)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.BANK)
    opening_balance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, choices=CURRENCY_CHOICES, default="USD")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE, related_name="finance_accounts")

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["owner", "name"], name="finance_account_owner_name_uniq")]

    def __str__(self):
        return self.name


class Transfer(models.Model):
    source = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="transfers_out")
    destination = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="transfers_in")
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0.01)])
    date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE, related_name="finance_transfers")
    currency = models.CharField(max_length=3, choices=CURRENCY_CHOICES, default="USD")
    original_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    exchange_rate = models.DecimalField(max_digits=18, decimal_places=10, default=1)
    savings_goal = models.ForeignKey(
        "SavingsGoal",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="contribution_transfers",
    )

    class Meta:
        ordering = ["-date", "-created_at"]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.source_id and self.source_id == self.destination_id:
            raise ValidationError("Choose two different accounts for a transfer.")


class Budget(models.Model):
    category = models.CharField(max_length=20, choices=EXPENSE_CATEGORY_CHOICES)
    monthly_limit = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["category"]
        constraints = [models.UniqueConstraint(fields=["owner", "category"], name="finance_budget_owner_category_uniq")]

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE, related_name="finance_budgets")

    def __str__(self):
        return f"{self.category} budget"


class SavingsGoal(models.Model):
    name = models.CharField(max_length=50)
    target = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    saved = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )
    target_date = models.DateField(null=True, blank=True)
    duration_months = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
    )
    monthly_contribution = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0.01)],
    )
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE, related_name="finance_savings_goals")

    class Meta:
        ordering = ["id"]

    @property
    def progress(self):
        return min(float(self.saved / self.target * 100), 100)

    def __str__(self):
        return self.name


class RecurringPayment(models.Model):
    class Frequency(models.TextChoices):
        WEEKLY = "weekly", _("Weekly")
        MONTHLY = "monthly", _("Monthly")
        YEARLY = "yearly", _("Yearly")

    name = models.CharField(max_length=50)
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    frequency = models.CharField(max_length=7, choices=Frequency.choices)
    next_date = models.DateField()
    kind = models.CharField(max_length=7, choices=Transaction.Kind.choices)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default="Other")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE, related_name="finance_recurring_payments")
    account = models.ForeignKey(Account, null=True, blank=True, on_delete=models.SET_NULL, related_name="recurring_items")
    currency = models.CharField(max_length=3, choices=CURRENCY_CHOICES, default="USD")
    original_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    exchange_rate = models.DecimalField(max_digits=18, decimal_places=10, default=1)

    class Meta:
        ordering = ["next_date", "name"]

    def __str__(self):
        return self.name


class PlannedTransaction(models.Model):
    description = models.CharField(max_length=60)
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0.01)])
    kind = models.CharField(max_length=7, choices=Transaction.Kind.choices)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default="Other")
    date = models.DateField()
    account = models.ForeignKey(Account, null=True, blank=True, on_delete=models.SET_NULL, related_name="planned_transactions")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="finance_planned_transactions")
    currency = models.CharField(max_length=3, choices=CURRENCY_CHOICES, default="USD")
    original_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    exchange_rate = models.DecimalField(max_digits=18, decimal_places=10, default=1)

    class Meta:
        ordering = ["date", "id"]

    def __str__(self):
        return self.description


class NetWorthSnapshot(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="finance_net_worth_snapshots")
    date = models.DateField()
    amount = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        ordering = ["date"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "date"], name="finance_networth_owner_date_uniq")
        ]


class ExchangeRate(models.Model):
    currency = models.CharField(max_length=3, choices=CURRENCY_CHOICES, unique=True)
    units_per_usd = models.DecimalField(max_digits=18, decimal_places=8)
    effective_date = models.DateField()
    fetched_at = models.DateTimeField()
    source = models.CharField(max_length=20, default="manual")

    class Meta:
        ordering = ["currency"]


class ActiveUserSession(models.Model):
    """Track the one browser session currently allowed for each user."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="finance_active_session",
    )
    session_key = models.CharField(max_length=40)
    updated_at = models.DateTimeField(auto_now=True)


class AuditLog(models.Model):
    class Action(models.TextChoices):
        CREATE = "create", _("Created")
        UPDATE = "update", _("Updated")
        DELETE = "delete", _("Deleted")
        IMPORT = "import", _("Imported")
        RESTORE = "restore", _("Restored")
        LOGIN = "login", _("Signed in")
        LOGOUT = "logout", _("Signed out")

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="finance_audit_logs",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.SET_NULL,
        related_name="finance_audit_actions",
    )
    action = models.CharField(max_length=12, choices=Action.choices)
    object_type = models.CharField(max_length=40)
    object_id = models.CharField(max_length=40, blank=True)
    description = models.CharField(max_length=255)
    changes = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
