from django import forms

from .models import (
    Account,
    Budget,
    CURRENCY_CHOICES,
    EXPENSE_CATEGORY_CHOICES,
    PlannedTransaction,
    RecurringPayment,
    SavingsGoal,
    Transaction,
    Transfer,
)


class StyledModelForm(forms.ModelForm):
    def style_fields(self):
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"


class TransactionForm(StyledModelForm):
    currency = forms.ChoiceField(choices=CURRENCY_CHOICES, required=False)

    class Meta:
        model = Transaction
        fields = ["description", "amount", "kind", "category", "date", "account", "currency"]
        widgets = {
            "amount": forms.NumberInput(attrs={"min": "0.01", "step": "0.01", "placeholder": "0.00"}),
            "date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            self.fields["account"].queryset = Account.objects.filter(owner=user)
        self.style_fields()


class BudgetForm(StyledModelForm):
    class Meta:
        model = Budget
        fields = ["category", "monthly_limit"]
        widgets = {
            "monthly_limit": forms.NumberInput(attrs={"min": "0.01", "step": "0.01", "placeholder": "0.00"}),
        }

    def __init__(self, *args, available_categories=None, **kwargs):
        super().__init__(*args, **kwargs)
        if available_categories is not None:
            self.fields["category"].choices = [
                choice for choice in EXPENSE_CATEGORY_CHOICES if choice[0] in available_categories
            ]
        self.style_fields()


class SavingsGoalForm(StyledModelForm):
    class Meta:
        model = SavingsGoal
        fields = ["name", "target", "saved", "target_date"]
        widgets = {
            "target": forms.NumberInput(attrs={"min": "0.01", "step": "0.01", "placeholder": "0.00"}),
            "saved": forms.NumberInput(attrs={"min": "0", "step": "0.01", "value": "0"}),
            "target_date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.style_fields()


class AddSavingsForm(forms.Form):
    source = forms.ModelChoiceField(
        queryset=Account.objects.none(),
        widget=forms.Select(attrs={"class": "form-control"}),
    )
    destination = forms.ModelChoiceField(
        queryset=Account.objects.none(),
        widget=forms.Select(attrs={"class": "form-control"}),
    )
    amount = forms.DecimalField(
        min_value=0.01,
        max_digits=12,
        decimal_places=2,
        widget=forms.NumberInput(
            attrs={"class": "form-control", "min": "0.01", "step": "0.01", "placeholder": "0.00"}
        ),
    )
    date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"})
    )
    currency = forms.ChoiceField(
        choices=CURRENCY_CHOICES,
        widget=forms.Select(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            accounts = Account.objects.filter(owner=user)
            self.fields["source"].queryset = accounts
            self.fields["destination"].queryset = accounts

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("source") and cleaned.get("source") == cleaned.get("destination"):
            self.add_error("destination", "Choose a different savings account.")
        return cleaned


class RecurringPaymentForm(StyledModelForm):
    currency = forms.ChoiceField(choices=CURRENCY_CHOICES, required=False)

    class Meta:
        model = RecurringPayment
        fields = ["name", "amount", "frequency", "next_date", "kind", "category", "account", "currency"]
        widgets = {
            "amount": forms.NumberInput(attrs={"min": "0.01", "step": "0.01", "placeholder": "0.00"}),
            "next_date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            self.fields["account"].queryset = Account.objects.filter(owner=user)
        self.style_fields()


class AccountForm(StyledModelForm):
    class Meta:
        model = Account
        fields = ["name", "kind", "opening_balance", "currency"]
        widgets = {"opening_balance": forms.NumberInput(attrs={"step": "0.01", "placeholder": "0.00"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.style_fields()


class TransferForm(StyledModelForm):
    currency = forms.ChoiceField(choices=CURRENCY_CHOICES, required=False)

    class Meta:
        model = Transfer
        fields = ["source", "destination", "amount", "date", "currency"]
        widgets = {
            "amount": forms.NumberInput(attrs={"min": "0.01", "step": "0.01", "placeholder": "0.00"}),
            "date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            self.fields["source"].queryset = Account.objects.filter(owner=user)
            self.fields["destination"].queryset = Account.objects.filter(owner=user)
        self.style_fields()

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("source") and cleaned.get("source") == cleaned.get("destination"):
            self.add_error("destination", "Choose a different destination account.")
        return cleaned


class PlannedTransactionForm(StyledModelForm):
    currency = forms.ChoiceField(choices=CURRENCY_CHOICES, required=False)

    class Meta:
        model = PlannedTransaction
        fields = ["description", "amount", "kind", "category", "date", "account", "currency"]
        widgets = {
            "amount": forms.NumberInput(attrs={"min": "0.01", "step": "0.01", "placeholder": "0.00"}),
            "date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            self.fields["account"].queryset = Account.objects.filter(owner=user)
        self.style_fields()
