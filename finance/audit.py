from datetime import date
from decimal import Decimal, InvalidOperation

from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _

from .models import Account, AuditLog, CATEGORY_CHOICES, CURRENCY_CHOICES, RecurringPayment, Transaction


FIELD_LABELS = {
    "account": _("Account"),
    "category": _("Category"),
    "date": _("Date"),
    "description": _("Description"),
    "frequency": _("Repeats"),
    "kind": _("Type"),
    "monthly_limit": _("Monthly limit"),
    "name": _("Name"),
    "next_date": _("Next date"),
    "saved": _("Already put aside"),
    "source": _("From account"),
    "target": _("Target"),
    "target_date": _("Target date"),
    "destination": _("To account"),
}

ACTION_TEXT = {
    AuditLog.Action.CREATE: _("added"),
    AuditLog.Action.UPDATE: _("updated"),
    AuditLog.Action.DELETE: _("deleted"),
    AuditLog.Action.IMPORT: _("imported"),
    AuditLog.Action.RESTORE: _("restored a backup"),
    AuditLog.Action.LOGIN: _("signed in"),
    AuditLog.Action.LOGOUT: _("signed out"),
}

OBJECT_LABELS = {
    "Transaction": _("transaction"),
    "Account": _("account"),
    "Transfer": _("transfer"),
    "Savings transfer": _("savings transfer"),
    "Budget": _("budget"),
    "Savings goal": _("savings goal"),
    "Recurring item": _("regular payment"),
    "Planned transaction": _("planned transaction"),
    "Preference": _("preference"),
    "Backup": _("backup"),
    "Session": _("account"),
}

HIDDEN_FIELDS = {"exchange_rate", "original_amount", "owner", "id"}


def _format_amount(value, currency):
    if value in (None, ""):
        return _("Not set")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return str(value)
    formatted = f"{amount:,.2f}"
    if formatted.endswith(".00"):
        formatted = formatted[:-3]
    return f"{currency} {formatted}"


def _format_value(field, value, account_names):
    if value in (None, ""):
        if field in {"account", "source", "destination"}:
            return _("Not assigned")
        return _("Not set")
    if field in {"account", "source", "destination"}:
        return account_names.get(str(value), _("Account no longer available"))
    if field in {"date", "next_date", "target_date"}:
        try:
            return date_format(date.fromisoformat(str(value)), "DATE_FORMAT")
        except ValueError:
            return str(value)
    if field == "kind":
        return dict(Transaction.Kind.choices).get(value, str(value).replace("_", " ").capitalize())
    if field == "frequency":
        return dict(RecurringPayment.Frequency.choices).get(value, str(value).replace("_", " ").capitalize())
    if field == "category":
        return dict(CATEGORY_CHOICES).get(value, value)
    if field == "currency":
        return str(value).upper()
    return str(value)


def present_audit_logs(logs, owner):
    account_names = {
        str(account.pk): account.name
        for account in Account.objects.filter(owner=owner)
    }
    entries = []
    for log in logs:
        changes = log.changes or {}
        after = {
            field: values.get("after")
            for field, values in changes.items()
            if isinstance(values, dict)
        }
        before = {
            field: values.get("before")
            for field, values in changes.items()
            if isinstance(values, dict)
        }
        actor = log.actor.username if log.actor else "System"
        verb = ACTION_TEXT.get(log.action, log.get_action_display().lower())
        if log.action in {AuditLog.Action.LOGIN, AuditLog.Action.LOGOUT}:
            action_text = verb
        elif log.object_type == "Transaction" and after.get("kind", before.get("kind")):
            kind = after.get("kind", before.get("kind"))
            action_text = f"{verb} {str(kind).lower()}"
        else:
            action_text = f"{verb} {OBJECT_LABELS.get(log.object_type, log.object_type.lower())}"

        details = []
        is_transaction = log.object_type == "Transaction"
        if is_transaction:
            currency = after.get("currency") or before.get("currency") or "USD"
            if log.action == AuditLog.Action.DELETE:
                original_amount = before.get("original_amount") or before.get("amount")
                previous_original_amount = None
            else:
                original_amount = after.get("original_amount") or after.get("amount")
                previous_original_amount = before.get("original_amount") or before.get("amount")
            if original_amount is not None or previous_original_amount is not None:
                amount_text = _format_amount(original_amount, currency)
                if log.action == AuditLog.Action.UPDATE and previous_original_amount is not None:
                    old_currency = before.get("currency") or currency
                    amount_text = (
                        f"{_format_amount(previous_original_amount, old_currency)}"
                        f" → {amount_text}"
                    )
                details.append({"label": "Amount", "value": amount_text})

        display_values = after if log.action != AuditLog.Action.DELETE else before
        for field in (
            "category", "date", "account", "source", "destination",
            "frequency", "next_date", "monthly_limit", "target",
            "saved", "target_date",
        ):
            if field in display_values and field not in HIDDEN_FIELDS:
                value = _format_value(field, display_values[field], account_names)
                if log.action == AuditLog.Action.UPDATE and field in before:
                    old_value = _format_value(field, before[field], account_names)
                    value = f"{old_value} → {value}"
                details.append(
                    {
                        "label": FIELD_LABELS.get(field, field.replace("_", " ").title()),
                        "value": value,
                    }
                )
        if (
            is_transaction
            and log.action == AuditLog.Action.CREATE
            and "account" not in display_values
        ):
            details.append({"label": "Account", "value": "Not assigned"})
        entries.append(
            {
                "actor": actor,
                "action_text": action_text,
                "title": log.description,
                "details": details,
                "created_at": log.created_at,
            }
        )
    return entries


def _json_value(value):
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "pk"):
        return value.pk
    return value


def model_values(instance):
    values = {}
    for field in instance._meta.concrete_fields:
        if field.name in {"id", "owner", "created_at"}:
            continue
        values[field.name] = _json_value(getattr(instance, field.name))
    return values


def model_changes(before, after):
    if before is None:
        before = {}
    if after is None:
        after = {}
    return {
        field: {
            "before": before.get(field),
            "after": after.get(field),
        }
        for field in sorted(set(before) | set(after))
        if before.get(field) != after.get(field)
    }


def create_audit_log(request, action, object_type, description, changes=None, object_id="", owner=None, actor=None):
    user = getattr(request, "user", None)
    owner = owner or (user if getattr(user, "is_authenticated", False) else None)
    if owner is None:
        return None

    ip_address = None
    if request is not None:
        forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
        ip_address = (forwarded_for.split(",")[0].strip() if forwarded_for else request.META.get("REMOTE_ADDR"))

    return AuditLog.objects.create(
        owner=owner,
        actor=actor or (user if getattr(user, "is_authenticated", False) else None),
        action=action,
        object_type=object_type,
        object_id=str(object_id or ""),
        description=description,
        changes=changes or {},
        ip_address=ip_address,
    )
