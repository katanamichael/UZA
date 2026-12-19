import calendar
import csv
import json
import math
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO, TextIOWrapper
from xml.sax.saxutils import escape

from django import forms
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import ValidationError
from django.db import transaction as db_transaction
from django.db.utils import IntegrityError
from django.db.models import Q, Sum
from django.db.models.functions import ExtractYear
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _, gettext_lazy
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .forms import (
    AccountForm,
    AddSavingsForm,
    BudgetForm,
    PlannedTransactionForm,
    RecurringPaymentForm,
    SavingsGoalForm,
    TransactionForm,
    TransferForm,
    RegistrationForm,
)
from .models import (
    Account,
    ActiveUserSession,
    AuditLog,
    Budget,
    CURRENCY_CHOICES,
    EXPENSE_CATEGORY_CHOICES,
    NetWorthSnapshot,
    PlannedTransaction,
    RecurringPayment,
    SavingsGoal,
    Transaction,
    Transfer,
)
from .currency import MANUAL_RATES, get_exchange_rates, usd_per_unit
from .audit import create_audit_log, model_changes, model_values, present_audit_logs


CURRENCIES = {
    code: label.split(" ", 1)[1] for code, label in CURRENCY_CHOICES
}

PAGE_TEMPLATES = {
    "dashboard": "finance/dashboard.html",
    "transactions": "finance/transactions.html",
    "budgets": "finance/budgets.html",
    "savings_goals": "finance/savings_goals.html",
    "reports": "finance/reports.html",
    "backups": "finance/backups.html",
    "audit_log": "finance/audit_log.html",
    "notifications": "finance/notifications.html",
}

PAGE_TITLES = {
    "dashboard": gettext_lazy("Overview"),
    "transactions": gettext_lazy("Transactions"),
    "budgets": gettext_lazy("Budgets"),
    "savings_goals": gettext_lazy("Savings goals"),
    "reports": gettext_lazy("Insights"),
    "backups": gettext_lazy("Backups"),
    "audit_log": gettext_lazy("Activity"),
    "notifications": gettext_lazy("Reminders"),
}

CENT = Decimal("0.01")
PERIOD_CHOICES = (
    ("all", gettext_lazy("All time")),
    ("day", gettext_lazy("Daily")),
    ("week", gettext_lazy("Weekly")),
    ("month", gettext_lazy("Monthly")),
    ("quarter", gettext_lazy("Quarterly")),
    ("year", gettext_lazy("Yearly")),
)


def _period_range(period, anchor):
    """Return inclusive dates and a label for the selected reporting period."""
    if period == "day":
        start = end = anchor
    elif period == "week":
        start = anchor - timedelta(days=anchor.weekday())
        end = start + timedelta(days=6)
    elif period == "month":
        start = date(anchor.year, anchor.month, 1)
        end = date(anchor.year, anchor.month, calendar.monthrange(anchor.year, anchor.month)[1])
    elif period == "quarter":
        first_month = ((anchor.month - 1) // 3) * 3 + 1
        start = date(anchor.year, first_month, 1)
        last_month = first_month + 2
        end = date(anchor.year, last_month, calendar.monthrange(anchor.year, last_month)[1])
    elif period == "year":
        start, end = date(anchor.year, 1, 1), date(anchor.year, 12, 31)
    else:
        return None, None, _("All time")
    return start, end, f"{date_format(start, 'DATE_FORMAT')} – {date_format(end, 'DATE_FORMAT')}"


def _current_page(request):
    page = getattr(request.resolver_match, "url_name", "dashboard")
    return page if page in PAGE_TEMPLATES else "dashboard"


def _redirect_current_page(request):
    return redirect(f"finance:{_current_page(request)}")


@login_required
def audit_log(request):
    logs = AuditLog.objects.filter(owner=request.user).select_related("actor")[:200]
    rates, fx_source, fx_effective_date = get_exchange_rates()
    return render(
        request,
        "finance/audit_log.html",
        {
            "audit_logs": present_audit_logs(logs, request.user),
            "active_page": "audit_log",
            "page_title": _("Activity"),
            "fx_source": fx_source,
            "fx_effective_date": fx_effective_date,
        },
    )


def _finance_notifications(user, currency):
    today = timezone.localdate()
    rates, fx_source, fx_effective_date = get_exchange_rates()
    current_month = date(today.year, today.month, 1)
    next_month = date(
        today.year + (today.month == 12),
        today.month % 12 + 1,
        1,
    )
    notifications = []

    for budget in Budget.objects.filter(owner=user):
        rollover = Decimal("0.00")
        created_date = timezone.localtime(budget.created_at).date()
        budget_month = date(created_date.year, created_date.month, 1)
        while budget_month < current_month:
            following_month = date(
                budget_month.year + (budget_month.month == 12),
                budget_month.month % 12 + 1,
                1,
            )
            previous_spending = (
                Transaction.objects.filter(
                    owner=user,
                    category=budget.category,
                    kind=Transaction.Kind.EXPENSE,
                    date__gte=budget_month,
                    date__lt=following_month,
                ).aggregate(total=Sum("amount"))["total"]
                or Decimal("0.00")
            )
            rollover = max(budget.monthly_limit + rollover - previous_spending, Decimal("0.00"))
            budget_month = following_month

        spent = (
            Transaction.objects.filter(
                owner=user,
                category=budget.category,
                kind=Transaction.Kind.EXPENSE,
                date__gte=current_month,
                date__lt=next_month,
            ).aggregate(total=Sum("amount"))["total"]
            or Decimal("0.00")
        )
        available = budget.monthly_limit + rollover
        if spent > available:
            kind = "warning"
            message = _("%(category)s is over budget this month.") % {"category": budget.category}
        elif available and spent / available >= Decimal("0.9"):
            kind = "notice"
            message = _("%(category)s has less than 10%% of its budget left.") % {"category": budget.category}
        else:
            continue
        notifications.append(
            {
                "kind": kind,
                "icon": "▤",
                "title": _("Budget alert"),
                "message": message,
                "detail": _("%(spent)s spent of %(available)s") % {
                    "spent": f"{CURRENCIES.get(currency, '$')}{convert_currency(spent, currency, rates):,.2f}",
                    "available": f"{CURRENCIES.get(currency, '$')}{convert_currency(available, currency, rates):,.2f}",
                },
            }
        )

    contributions_by_goal = {
        row["savings_goal_id"]: row["total"]
        for row in Transfer.objects.filter(
            owner=user,
            savings_goal__isnull=False,
            date__gte=current_month,
            date__lt=next_month,
        ).values("savings_goal_id").annotate(total=Sum("amount"))
    }
    for goal in SavingsGoal.objects.filter(owner=user, monthly_contribution__isnull=False):
        if goal.saved >= goal.target:
            continue
        contributed = contributions_by_goal.get(goal.pk, Decimal("0.00"))
        remaining_this_month = max(goal.monthly_contribution - contributed, Decimal("0.00"))
        if remaining_this_month:
            notifications.append(
                {
                    "kind": "notice",
                    "icon": "◎",
                    "title": _("Savings plan reminder"),
                    "message": _("%(goal)s: your monthly savings plan is waiting for you.") % {"goal": goal.name},
                    "detail": (
                        _("%(contributed)s of %(planned)s added · %(remaining)s to go") % {
                            "contributed": f"{CURRENCIES.get(currency, '$')}{convert_currency(contributed, currency, rates):,.2f}",
                            "planned": f"{CURRENCIES.get(currency, '$')}{convert_currency(goal.monthly_contribution, currency, rates):,.2f}",
                            "remaining": f"{CURRENCIES.get(currency, '$')}{convert_currency(remaining_this_month, currency, rates):,.2f}",
                        }
                    ),
                }
            )

    recurring_items = RecurringPayment.objects.filter(owner=user).order_by("next_date", "name")
    for item in recurring_items:
        if item.next_date <= today + timedelta(days=7):
            notifications.append(
                {
                    "kind": "notice",
                    "icon": "⟳",
                    "title": _("Coming up soon"),
                    "message": _("%(name)s is due %(date)s.") % {
                        "name": item.name,
                        "date": date_format(item.next_date, "SHORT_DATE_FORMAT"),
                    },
                    "detail": f"{CURRENCIES.get(currency, '$')}{convert_currency(item.amount, currency, rates):,.2f} · {item.get_frequency_display()}",
                }
            )

    return notifications, rates, fx_source, fx_effective_date


@login_required
def notifications(request):
    currency = request.session.get("currency", "USD")
    items, rates, fx_source, fx_effective_date = _finance_notifications(request.user, currency)
    return render(
        request,
        "finance/notifications.html",
        {
            "notifications": items,
            "currency": currency,
            "currency_symbol": CURRENCIES.get(currency, "$"),
            "currencies": CURRENCIES.items(),
            "active_page": "notifications",
            "page_title": _("Reminders"),
            "fx_source": fx_source,
            "fx_effective_date": fx_effective_date,
        },
    )


def convert_currency(amount, currency, rates=None):
    """Convert a USD-stored amount to the selected display currency."""
    if rates is None:
        rates, _, _ = get_exchange_rates()
    rate = rates.get(currency, Decimal("1"))
    return (Decimal(amount) * rate).quantize(CENT, rounding=ROUND_HALF_UP)


def to_base_currency(amount, currency, rates=None):
    """Convert an amount entered in the selected currency back to stored USD."""
    if rates is None:
        rates, _, _ = get_exchange_rates()
    rate = rates.get(currency, Decimal("1"))
    return (Decimal(amount) / rate).quantize(CENT, rounding=ROUND_HALF_UP)


def next_occurrence(current, frequency):
    if frequency == RecurringPayment.Frequency.WEEKLY:
        from datetime import timedelta
        return current + timedelta(days=7)
    if frequency == RecurringPayment.Frequency.YEARLY:
        year, month = current.year + 1, current.month
    else:
        year, month = current.year + (current.month == 12), current.month % 12 + 1
    return date(year, month, min(current.day, calendar.monthrange(year, month)[1]))


@login_required
def export_transactions(request):
    currency = request.session.get("currency", "USD")
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = "attachment; filename=ledgerly-transactions.csv"
    writer = csv.writer(response)
    writer.writerow(["date", "description", "amount", "kind", "category", "account", f"currency ({currency})"])
    for item in Transaction.objects.filter(owner=request.user).select_related("account"):
        writer.writerow([item.date.isoformat(), item.description, convert_currency(item.amount, currency), item.kind, item.category, item.account.name if item.account else "", currency])
    return response


def _finance_export_data(user):
    return {
        "accounts": list(Account.objects.filter(owner=user).order_by("name")),
        "transactions": list(
            Transaction.objects.filter(owner=user)
            .select_related("account")
            .order_by("date", "pk")
        ),
        "transfers": list(
            Transfer.objects.filter(owner=user)
            .select_related("source", "destination", "savings_goal")
            .order_by("date", "pk")
        ),
        "budgets": list(Budget.objects.filter(owner=user).order_by("category")),
        "goals": list(SavingsGoal.objects.filter(owner=user).order_by("pk")),
        "recurring_items": list(
            RecurringPayment.objects.filter(owner=user)
            .select_related("account")
            .order_by("next_date", "pk")
        ),
        "planned_transactions": list(
            PlannedTransaction.objects.filter(owner=user)
            .select_related("account")
            .order_by("date", "pk")
        ),
        "net_worth_snapshots": list(
            NetWorthSnapshot.objects.filter(owner=user).order_by("date", "pk")
        ),
    }


def _excel_cell_value(cell, value):
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"
    elif isinstance(value, Decimal):
        cell.number_format = '#,##0.00;[Red]-#,##0.00'
    elif isinstance(value, (date, datetime)):
        cell.number_format = "yyyy-mm-dd"


def _write_excel_sheet(workbook, title, headers, rows):
    sheet = workbook.create_sheet(title)
    sheet.freeze_panes = "A2"
    for row_index, row in enumerate([headers, *rows], start=1):
        for column_index, value in enumerate(row, start=1):
            _excel_cell_value(sheet.cell(row=row_index, column=column_index), value)
    header_fill = PatternFill(fill_type="solid", fgColor="183B2C")
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = header_fill
    sheet.auto_filter.ref = sheet.dimensions
    for column_index, column_cells in enumerate(sheet.columns, start=1):
        max_length = max(
            (len(str(cell.value)) for cell in column_cells if cell.value is not None),
            default=10,
        )
        sheet.column_dimensions[get_column_letter(column_index)].width = min(
            max(max_length + 2, 12), 42
        )
    return sheet


@login_required
def export_excel(request):
    data = _finance_export_data(request.user)
    output = BytesIO()
    workbook = Workbook()
    workbook.remove(workbook.active)
    workbook.properties.creator = "Ledgerly"
    workbook.properties.title = "Ledgerly Finance Export"

    income = sum(
        (item.amount for item in data["transactions"] if item.kind == Transaction.Kind.INCOME),
        Decimal("0.00"),
    )
    expenses = sum(
        (item.amount for item in data["transactions"] if item.kind == Transaction.Kind.EXPENSE),
        Decimal("0.00"),
    )
    summary = workbook.create_sheet("Summary")
    summary_rows = [
        ("Generated", timezone.localtime().replace(microsecond=0).isoformat()),
        ("Base currency", "USD"),
        ("Total income (USD)", income),
        ("Total expenses (USD)", expenses),
        ("Net cash flow (USD)", income - expenses),
        ("Accounts", len(data["accounts"])),
        ("Transactions", len(data["transactions"])),
        ("Transfers", len(data["transfers"])),
        ("Budgets", len(data["budgets"])),
        ("Savings goals", len(data["goals"])),
        ("Recurring items", len(data["recurring_items"])),
        ("Planned transactions", len(data["planned_transactions"])),
        ("Net-worth snapshots", len(data["net_worth_snapshots"])),
    ]
    for row_index, row in enumerate([("Ledgerly Finance Export", ""), *summary_rows], start=1):
        for column_index, value in enumerate(row, start=1):
            _excel_cell_value(summary.cell(row=row_index, column=column_index), value)
    summary["A1"].font = Font(bold=True, size=16, color="183B2C")
    summary.column_dimensions["A"].width = 30
    summary.column_dimensions["B"].width = 36

    _write_excel_sheet(
        workbook,
        "Accounts",
        ("ID", "Name", "Type", "Currency", "Opening balance (USD)"),
        (
            (item.pk, item.name, item.get_kind_display(), item.currency, item.opening_balance)
            for item in data["accounts"]
        ),
    )
    _write_excel_sheet(
        workbook,
        "Transactions",
        ("ID", "Date", "Description", "Type", "Category", "Account", "Amount (USD)", "Original amount", "Currency", "USD per currency unit"),
        (
            (
                item.pk, item.date, item.description, item.get_kind_display(),
                item.category, item.account.name if item.account else "",
                item.amount,
                item.original_amount if item.original_amount is not None else item.amount,
                item.currency,
                item.exchange_rate,
            )
            for item in data["transactions"]
        ),
    )
    _write_excel_sheet(
        workbook,
        "Transfers",
        ("ID", "Date", "Source account", "Destination account", "Savings goal", "Amount (USD)", "Original amount", "Currency", "USD per currency unit"),
        (
            (
                item.pk, item.date, item.source.name, item.destination.name,
                item.savings_goal.name if item.savings_goal else "",
                item.amount,
                item.original_amount if item.original_amount is not None else item.amount,
                item.currency,
                item.exchange_rate,
            )
            for item in data["transfers"]
        ),
    )
    _write_excel_sheet(
        workbook,
        "Budgets",
        ("ID", "Category", "Monthly limit (USD)", "Created"),
        (
            (item.pk, item.category, item.monthly_limit, timezone.localtime(item.created_at).date())
            for item in data["budgets"]
        ),
    )
    _write_excel_sheet(
        workbook,
        "Savings Goals",
        ("ID", "Name", "Target (USD)", "Saved (USD)", "Target date"),
        ((item.pk, item.name, item.target, item.saved, item.target_date) for item in data["goals"]),
    )
    _write_excel_sheet(
        workbook,
        "Recurring Items",
        ("ID", "Name", "Type", "Category", "Account", "Amount (USD)", "Original amount", "Currency", "USD per currency unit", "Frequency", "Next date"),
        (
            (
                item.pk, item.name, item.get_kind_display(), item.category,
                item.account.name if item.account else "", item.amount,
                item.original_amount if item.original_amount is not None else item.amount,
                item.currency, item.exchange_rate, item.get_frequency_display(),
                item.next_date,
            )
            for item in data["recurring_items"]
        ),
    )
    _write_excel_sheet(
        workbook,
        "Planned Transactions",
        ("ID", "Date", "Description", "Type", "Category", "Account", "Amount (USD)", "Original amount", "Currency", "USD per currency unit"),
        (
            (
                item.pk, item.date, item.description, item.get_kind_display(),
                item.category, item.account.name if item.account else "",
                item.amount,
                item.original_amount if item.original_amount is not None else item.amount,
                item.currency, item.exchange_rate,
            )
            for item in data["planned_transactions"]
        ),
    )
    _write_excel_sheet(
        workbook,
        "Net Worth History",
        ("Date", "Net worth (USD)"),
        ((item.date, item.amount) for item in data["net_worth_snapshots"]),
    )
    workbook.save(output)
    response = HttpResponse(
        output.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="ledgerly-finances.xlsx"'
    return response


def _pdf_cell(value, style):
    text = "" if value is None else str(value)
    return Paragraph(escape(text), style)


def _pdf_section(story, styles, title, headers, rows, widths):
    story.append(Paragraph(escape(title), styles["Heading2"]))
    rows = list(rows)
    if not rows:
        story.append(Paragraph("No records.", styles["BodyText"]))
        story.append(Spacer(1, 5 * mm))
        return
    cell_style = styles["LedgerCell"]
    table_data = [[_pdf_cell(value, styles["LedgerHeader"]) for value in headers]]
    table_data.extend(
        [[_pdf_cell(value, cell_style) for value in row] for row in rows]
    )
    table = LongTable(table_data, colWidths=widths, repeatRows=1, splitByRow=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#183b2c")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#dce3dc")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f7f4")]),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(table)
    story.append(Spacer(1, 6 * mm))


@login_required
def export_pdf(request):
    data = _finance_export_data(request.user)
    output = BytesIO()
    document = SimpleDocTemplate(
        output,
        pagesize=landscape(A4),
        rightMargin=12 * mm,
        leftMargin=12 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title="Ledgerly Finance Report",
        author="Ledgerly",
    )
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(
        name="LedgerCell",
        parent=styles["BodyText"],
        fontName="Helvetica",
        fontSize=7,
        leading=8.5,
        spaceAfter=0,
    ))
    styles.add(ParagraphStyle(
        name="LedgerHeader",
        parent=styles["LedgerCell"],
        fontName="Helvetica-Bold",
        textColor=colors.white,
    ))
    styles["Title"].alignment = TA_CENTER
    styles["Title"].textColor = colors.HexColor("#183b2c")

    income = sum(
        (item.amount for item in data["transactions"] if item.kind == Transaction.Kind.INCOME),
        Decimal("0.00"),
    )
    expenses = sum(
        (item.amount for item in data["transactions"] if item.kind == Transaction.Kind.EXPENSE),
        Decimal("0.00"),
    )
    story = [
        Paragraph("Ledgerly Finance Report", styles["Title"]),
        Spacer(1, 2 * mm),
        Paragraph(
            f"Generated {escape(timezone.localtime().strftime('%Y-%m-%d %H:%M'))}. "
            "Stored financial amounts are shown in USD; original transaction amounts and currencies are included where available.",
            styles["BodyText"],
        ),
        Spacer(1, 5 * mm),
    ]
    summary = Table(
        [
            ["Summary", "Amount / count"],
            ["Total income (USD)", f"{income:,.2f}"],
            ["Total expenses (USD)", f"{expenses:,.2f}"],
            ["Net cash flow (USD)", f"{income - expenses:,.2f}"],
            ["Transactions", str(len(data["transactions"]))],
            ["Accounts", str(len(data["accounts"]))],
            ["Transfers", str(len(data["transfers"]))],
        ],
        colWidths=[60 * mm, 45 * mm],
    )
    summary.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#183b2c")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#dce3dc")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f7f4")]),
        ("PADDING", (0, 0), (-1, -1), 5),
    ]))
    story.extend([summary, Spacer(1, 7 * mm)])

    _pdf_section(
        story, styles, "Accounts",
        ("ID", "Name", "Type", "Currency", "Opening balance (USD)"),
        (
            (item.pk, item.name, item.get_kind_display(), item.currency, f"{item.opening_balance:,.2f}")
            for item in data["accounts"]
        ),
        (15 * mm, 65 * mm, 45 * mm, 30 * mm, 45 * mm),
    )
    _pdf_section(
        story, styles, "Transactions",
        ("ID", "Date", "Description", "Type", "Category", "Account", "Amount (USD)", "Original", "Currency"),
        (
            (
                item.pk, item.date.isoformat(), item.description, item.get_kind_display(),
                item.category, item.account.name if item.account else "",
                f"{item.amount:,.2f}",
                f"{item.original_amount if item.original_amount is not None else item.amount:,.2f}",
                item.currency,
            )
            for item in data["transactions"]
        ),
        (10 * mm, 22 * mm, 48 * mm, 22 * mm, 32 * mm, 40 * mm, 28 * mm, 28 * mm, 18 * mm),
    )
    _pdf_section(
        story, styles, "Transfers",
        ("ID", "Date", "From", "To", "Savings goal", "Amount (USD)", "Original", "Currency"),
        (
            (
                item.pk, item.date.isoformat(), item.source.name, item.destination.name,
                item.savings_goal.name if item.savings_goal else "",
                f"{item.amount:,.2f}",
                f"{item.original_amount if item.original_amount is not None else item.amount:,.2f}",
                item.currency,
            )
            for item in data["transfers"]
        ),
        (10 * mm, 22 * mm, 42 * mm, 42 * mm, 42 * mm, 28 * mm, 28 * mm, 18 * mm),
    )
    _pdf_section(
        story, styles, "Budgets",
        ("ID", "Category", "Monthly limit (USD)", "Created"),
        (
            (
                item.pk, item.category, f"{item.monthly_limit:,.2f}",
                timezone.localtime(item.created_at).date().isoformat(),
            )
            for item in data["budgets"]
        ),
        (15 * mm, 60 * mm, 55 * mm, 35 * mm),
    )
    _pdf_section(
        story, styles, "Savings Goals",
        ("ID", "Name", "Target (USD)", "Saved (USD)", "Target date"),
        (
            (
                item.pk, item.name, f"{item.target:,.2f}", f"{item.saved:,.2f}",
                item.target_date.isoformat() if item.target_date else "",
            )
            for item in data["goals"]
        ),
        (15 * mm, 70 * mm, 45 * mm, 45 * mm, 35 * mm),
    )
    _pdf_section(
        story, styles, "Recurring Items",
        ("ID", "Name", "Type", "Category", "Account", "Amount (USD)", "Original amount", "Currency", "Frequency", "Next date"),
        (
            (
                item.pk, item.name, item.get_kind_display(), item.category,
                item.account.name if item.account else "", f"{item.amount:,.2f}",
                f"{item.original_amount if item.original_amount is not None else item.amount:,.2f}",
                item.currency,
                item.get_frequency_display(), item.next_date.isoformat(),
            )
            for item in data["recurring_items"]
        ),
        (10 * mm, 40 * mm, 22 * mm, 30 * mm, 37 * mm, 28 * mm, 27 * mm, 18 * mm, 25 * mm, 24 * mm),
    )
    _pdf_section(
        story, styles, "Planned Transactions",
        ("ID", "Date", "Description", "Type", "Category", "Account", "Amount (USD)", "Original amount", "Currency"),
        (
            (
                item.pk, item.date.isoformat(), item.description, item.get_kind_display(),
                item.category, item.account.name if item.account else "",
                f"{item.amount:,.2f}",
                f"{item.original_amount if item.original_amount is not None else item.amount:,.2f}",
                item.currency,
            )
            for item in data["planned_transactions"]
        ),
        (10 * mm, 22 * mm, 48 * mm, 20 * mm, 30 * mm, 38 * mm, 28 * mm, 27 * mm, 18 * mm),
    )
    _pdf_section(
        story, styles, "Net Worth History",
        ("Date", "Net worth (USD)"),
        ((item.date.isoformat(), f"{item.amount:,.2f}") for item in data["net_worth_snapshots"]),
        (45 * mm, 55 * mm),
    )
    document.build(story)
    response = HttpResponse(output.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="ledgerly-finances.pdf"'
    return response


@login_required
def export_backup(request):
    user = request.user
    data = {
        "format": "ledgerly-backup",
        "version": 1,
        "created_at": timezone.now().isoformat(),
        "currency": request.session.get("currency", "USD"),
        "accounts": [
            {
                "id": item.pk, "name": item.name, "kind": item.kind,
                "opening_balance": str(item.opening_balance), "currency": item.currency,
            }
            for item in Account.objects.filter(owner=user)
        ],
        "transactions": [
            {
                "description": item.description, "amount": str(item.amount),
                "original_amount": str(item.original_amount or item.amount),
                "currency": item.currency, "exchange_rate": str(item.exchange_rate),
                "kind": item.kind, "category": item.category, "date": item.date.isoformat(),
                "account": item.account_id,
            }
            for item in Transaction.objects.filter(owner=user)
        ],
        "transfers": [
            {
                "source": item.source_id, "destination": item.destination_id,
                "amount": str(item.amount),
                "original_amount": str(item.original_amount or item.amount),
                "currency": item.currency, "exchange_rate": str(item.exchange_rate),
                "date": item.date.isoformat(),
                "savings_goal": item.savings_goal_id,
            }
            for item in Transfer.objects.filter(owner=user)
        ],
        "budgets": [
            {
                "category": item.category, "monthly_limit": str(item.monthly_limit),
                "created_at": timezone.localtime(item.created_at).date().isoformat(),
            }
            for item in Budget.objects.filter(owner=user)
        ],
        "goals": [
            {
                "id": item.pk,
                "name": item.name, "target": str(item.target), "saved": str(item.saved),
                "target_date": item.target_date.isoformat() if item.target_date else None,
            }
            for item in SavingsGoal.objects.filter(owner=user)
        ],
        "recurring_items": [
            {
                "name": item.name, "amount": str(item.amount),
                "original_amount": str(item.original_amount or item.amount),
                "currency": item.currency, "exchange_rate": str(item.exchange_rate),
                "frequency": item.frequency, "next_date": item.next_date.isoformat(),
                "kind": item.kind, "category": item.category, "account": item.account_id,
            }
            for item in RecurringPayment.objects.filter(owner=user)
        ],
        "planned_transactions": [
            {
                "description": item.description, "amount": str(item.amount),
                "original_amount": str(item.original_amount or item.amount),
                "currency": item.currency, "exchange_rate": str(item.exchange_rate),
                "kind": item.kind, "category": item.category, "date": item.date.isoformat(),
                "account": item.account_id,
            }
            for item in PlannedTransaction.objects.filter(owner=user)
        ],
        "net_worth_snapshots": [
            {"date": item.date.isoformat(), "amount": str(item.amount)}
            for item in NetWorthSnapshot.objects.filter(owner=user)
        ],
    }
    response = HttpResponse(
        json.dumps(data, indent=2),
        content_type="application/json; charset=utf-8",
    )
    response["Content-Disposition"] = 'attachment; filename="ledgerly-backup.json"'
    return response


def _backup_decimal(record, field, default=None):
    value = record.get(field, default)
    if value is None:
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"Invalid decimal value for {field}.") from None
    if not result.is_finite():
        raise ValueError(f"Invalid decimal value for {field}.")
    return result


def _backup_date(record, field, optional=False):
    value = record.get(field)
    if optional and value in (None, ""):
        return None
    parsed = parse_date(str(value)) if value else None
    if parsed is None:
        raise ValueError(f"Invalid date value for {field}.")
    return parsed


def _backup_account(account_map, account_id):
    if account_id in (None, ""):
        return None
    try:
        return account_map[str(account_id)]
    except KeyError:
        raise ValueError("A backup record refers to an account that is missing.") from None


def _backup_goal(goal_map, goal_id):
    if goal_id in (None, ""):
        return None
    try:
        return goal_map[str(goal_id)]
    except KeyError:
        raise ValueError("A backup transfer refers to a savings goal that is missing.") from None


def restore_backup(user, payload):
    expected_lists = (
        "accounts", "transactions", "transfers", "budgets", "goals",
        "recurring_items", "planned_transactions", "net_worth_snapshots",
    )
    if not isinstance(payload, dict) or payload.get("format") != "ledgerly-backup" or payload.get("version") != 1:
        raise ValueError("This is not a supported Ledgerly backup.")
    if any(not isinstance(payload.get(key), list) for key in expected_lists):
        raise ValueError("The backup is incomplete or has an invalid structure.")
    if sum(len(payload[key]) for key in expected_lists) > 20000:
        raise ValueError("This backup contains too many records.")
    if any(
        not isinstance(record, dict)
        for key in expected_lists
        for record in payload[key]
    ):
        raise ValueError("Every backup record must be a JSON object.")
    account_ids = [str(record.get("id")) for record in payload["accounts"]]
    if any(record.get("id") is None for record in payload["accounts"]) or len(account_ids) != len(set(account_ids)):
        raise ValueError("Account identifiers in the backup must be present and unique.")
    goal_ids = [str(record["id"]) for record in payload["goals"] if "id" in record]
    if len(goal_ids) != len(set(goal_ids)):
        raise ValueError("Savings goal identifiers in the backup must be unique.")

    account_map = {}
    goal_map = {}
    with db_transaction.atomic():
        PlannedTransaction.objects.filter(owner=user).delete()
        Transfer.objects.filter(owner=user).delete()
        Transaction.objects.filter(owner=user).delete()
        RecurringPayment.objects.filter(owner=user).delete()
        SavingsGoal.objects.filter(owner=user).delete()
        Budget.objects.filter(owner=user).delete()
        Account.objects.filter(owner=user).delete()
        NetWorthSnapshot.objects.filter(owner=user).delete()

        for record in payload["accounts"]:
            if not isinstance(record, dict) or "id" not in record:
                raise ValueError("An account entry in the backup is invalid.")
            account = Account(
                owner=user,
                name=str(record.get("name", "")),
                kind=record.get("kind", Account.Kind.BANK),
                opening_balance=_backup_decimal(record, "opening_balance", "0"),
                currency=record.get("currency", "USD"),
            )
            account.full_clean()
            account.save()
            account_map[str(record["id"])] = account

        for record in payload["transactions"]:
            if not isinstance(record, dict):
                raise ValueError("A transaction entry in the backup is invalid.")
            transaction_item = Transaction(
                owner=user,
                description=str(record.get("description", "")),
                amount=_backup_decimal(record, "amount"),
                original_amount=_backup_decimal(record, "original_amount", record.get("amount")),
                exchange_rate=_backup_decimal(record, "exchange_rate", "1"),
                currency=record.get("currency", "USD"),
                kind=record.get("kind", ""),
                category=record.get("category", ""),
                date=_backup_date(record, "date"),
                account=_backup_account(account_map, record.get("account")),
            )
            transaction_item.full_clean()
            transaction_item.save()

        for record in payload["budgets"]:
            budget = Budget(
                owner=user,
                category=record.get("category", ""),
                monthly_limit=_backup_decimal(record, "monthly_limit"),
            )
            budget.full_clean()
            budget.save()
            created = _backup_date(record, "created_at", optional=True)
            if created:
                Budget.objects.filter(pk=budget.pk).update(
                    created_at=timezone.make_aware(datetime.combine(created, time.min))
                )

        for record in payload["goals"]:
            goal = SavingsGoal(
                owner=user,
                name=str(record.get("name", "")),
                target=_backup_decimal(record, "target"),
                saved=_backup_decimal(record, "saved", "0"),
                target_date=_backup_date(record, "target_date", optional=True),
            )
            goal.full_clean()
            goal.save()
            if "id" in record:
                goal_map[str(record["id"])] = goal

        for record in payload["transfers"]:
            transfer_item = Transfer(
                owner=user,
                source=_backup_account(account_map, record.get("source")),
                destination=_backup_account(account_map, record.get("destination")),
                amount=_backup_decimal(record, "amount"),
                original_amount=_backup_decimal(record, "original_amount", record.get("amount")),
                exchange_rate=_backup_decimal(record, "exchange_rate", "1"),
                currency=record.get("currency", "USD"),
                date=_backup_date(record, "date"),
                savings_goal=_backup_goal(goal_map, record.get("savings_goal")),
            )
            transfer_item.full_clean()
            transfer_item.save()

        for record in payload["recurring_items"]:
            recurring = RecurringPayment(
                owner=user,
                name=str(record.get("name", "")),
                amount=_backup_decimal(record, "amount"),
                original_amount=_backup_decimal(record, "original_amount", record.get("amount")),
                exchange_rate=_backup_decimal(record, "exchange_rate", "1"),
                currency=record.get("currency", "USD"),
                frequency=record.get("frequency", ""),
                next_date=_backup_date(record, "next_date"),
                kind=record.get("kind", ""),
                category=record.get("category", "Other"),
                account=_backup_account(account_map, record.get("account")),
            )
            recurring.full_clean()
            recurring.save()

        for record in payload["planned_transactions"]:
            planned = PlannedTransaction(
                owner=user,
                description=str(record.get("description", "")),
                amount=_backup_decimal(record, "amount"),
                original_amount=_backup_decimal(record, "original_amount", record.get("amount")),
                exchange_rate=_backup_decimal(record, "exchange_rate", "1"),
                currency=record.get("currency", "USD"),
                kind=record.get("kind", ""),
                category=record.get("category", "Other"),
                date=_backup_date(record, "date"),
                account=_backup_account(account_map, record.get("account")),
            )
            planned.full_clean()
            planned.save()

        for record in payload["net_worth_snapshots"]:
            snapshot = NetWorthSnapshot(
                owner=user,
                date=_backup_date(record, "date"),
                amount=_backup_decimal(record, "amount"),
            )
            snapshot.full_clean()
            snapshot.save()


@login_required
def account_settings(request):
    password_form = PasswordChangeForm(request.user)
    password_form.fields["old_password"].label = _("Current password")
    password_form.fields["new_password1"].label = _("New password")
    password_form.fields["new_password2"].label = _("Confirm new password")
    email_form = forms.EmailField(initial=request.user.email, required=True)
    if request.method == "POST":
        if request.POST.get("action") == "change_password":
            password_form = PasswordChangeForm(request.user, request.POST)
            password_form.fields["old_password"].label = _("Current password")
            password_form.fields["new_password1"].label = _("New password")
            password_form.fields["new_password2"].label = _("Confirm new password")
            if password_form.is_valid():
                password_form.save()
                from django.contrib.auth import update_session_auth_hash
                update_session_auth_hash(request, request.user)
                ActiveUserSession.objects.update_or_create(
                    user=request.user,
                    defaults={"session_key": request.session.session_key},
                )
                messages.success(request, _("Your password was changed."))
                return redirect("finance:settings")
        elif request.POST.get("action") == "update_email":
            email_form = forms.EmailField(required=True)
            try:
                email = email_form.clean(request.POST.get("email"))
                email = email.strip().lower()
                from django.contrib.auth import get_user_model
                if get_user_model().objects.filter(email__iexact=email).exclude(pk=request.user.pk).exists():
                    raise ValidationError(_("An account already uses this email address."))
                request.user.email = email
                request.user.save(update_fields=["email"])
                messages.success(request, _("Your recovery email was updated."))
                return redirect("finance:settings")
            except ValidationError as error:
                messages.error(request, str(error))
        elif request.POST.get("action") == "delete_account":
            if request.POST.get("confirm") != "yes":
                messages.error(request, _("Please confirm account deletion before continuing."))
            else:
                user = request.user
                logout(request)
                user.delete()
                messages.success(request, _("Your Ledgerly account and finance data were deleted."))
                return redirect("finance:login")
    return render(
        request,
        "finance/settings.html",
        {
            "password_form": password_form,
            "recovery_email": request.user.email,
            "active_page": "settings",
            "page_title": _("Account settings"),
        },
    )


def register(request):
    if request.user.is_authenticated:
        return redirect("finance:dashboard")
    form = RegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with db_transaction.atomic():
            user = form.save()
            models = [Transaction, Account, Transfer, Budget, SavingsGoal, RecurringPayment]
            has_owned_data = any(model.objects.filter(owner__isnull=False).exists() for model in models)
            if not has_owned_data:
                for model in models:
                    model.objects.filter(owner__isnull=True).update(owner=user)
        login(request, user)
        return redirect("finance:dashboard")
    return render(request, "registration/register.html", {"form": form})


@login_required
def dashboard(request):
    today = timezone.localdate()
    currency = request.session.get("currency", "USD")

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "set_currency":
            selected = request.POST.get("currency")
            if selected in CURRENCIES:
                request.session["currency"] = selected
                create_audit_log(
                    request,
                    "update",
                    "Preference",
                    _("Display currency changed"),
                    {"currency": {"before": currency, "after": selected}},
                )
            else:
                messages.error(request, _("Choose a supported currency."))
            return _redirect_current_page(request)
        if action == "restore_backup":
            upload = request.FILES.get("file")
            if request.POST.get("confirm_replace") != "yes":
                messages.error(request, _("Confirm that restoring will replace your current finance data."))
            elif not upload:
                messages.error(request, _("Choose a Ledgerly JSON backup to restore."))
            elif upload.size > 20 * 1024 * 1024:
                messages.error(request, _("The backup file must be 20 MB or smaller."))
            else:
                try:
                    payload = json.loads(upload.read().decode("utf-8"))
                    restore_backup(request.user, payload)
                    create_audit_log(
                        request,
                        "restore",
                        "Backup",
                        "Finance data restored from JSON backup",
                        owner=request.user,
                    )
                    backed_up_currency = payload.get("currency")
                    if backed_up_currency in CURRENCIES:
                        request.session["currency"] = backed_up_currency
                    messages.success(request, _("Your finance data was restored from the backup."))
                except (
                    UnicodeDecodeError,
                    json.JSONDecodeError,
                    ValueError,
                    ValidationError,
                    IntegrityError,
                    TypeError,
                    KeyError,
                ) as error:
                    messages.error(
                        request,
                        _("Backup restore failed; no data was changed. %(error)s") % {"error": error},
                    )
            return _redirect_current_page(request)
        if action == "transaction":
            item_id = request.POST.get("item_id")
            instance = get_object_or_404(Transaction, pk=item_id, owner=request.user) if item_id else None
            before_values = model_values(instance) if instance else None
            stored_amount = instance.amount if instance else None
            stored_original_amount = instance.original_amount if instance else None
            stored_exchange_rate = instance.exchange_rate if instance else None
            stored_currency = instance.currency if instance else None
            form = TransactionForm(request.POST, instance=instance, user=request.user)
            if form.is_valid():
                transaction = form.save(commit=False)
                input_currency = form.cleaned_data["currency"] or currency
                rates, fx_source, fx_effective_date = get_exchange_rates()
                original_amount = form.cleaned_data["amount"]
                if (
                    instance
                    and input_currency == stored_currency
                    and original_amount == (stored_original_amount or stored_amount)
                ):
                    transaction.amount = stored_amount
                    transaction.original_amount = stored_original_amount
                    transaction.exchange_rate = stored_exchange_rate
                else:
                    transaction.original_amount = original_amount
                    transaction.exchange_rate = usd_per_unit(input_currency, rates)
                    transaction.amount = to_base_currency(
                        original_amount, input_currency, rates
                    )
                transaction.currency = input_currency
                transaction.owner = request.user
                transaction.save()
                create_audit_log(
                    request,
                    "update" if item_id else "create",
                    "Transaction",
                    f"{transaction.description}",
                    model_changes(before_values, model_values(transaction)),
                    object_id=transaction.pk,
                )
                messages.success(request, _("Transaction updated.") if item_id else _("Transaction added."))
                return _redirect_current_page(request)
            return render_dashboard(request, today, currency, transaction_form=form, open_form="transaction-form")
        if action == "import_csv":
            upload = request.FILES.get("file")
            if not upload:
                messages.error(request, _("Choose a CSV file to import."))
            else:
                try:
                    reader = csv.DictReader(TextIOWrapper(upload.file, encoding="utf-8-sig"))
                    required = {"date", "description", "amount", "kind", "category"}
                    if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
                        raise ValueError("CSV needs date, description, amount, kind, and category columns.")
                    file_currency = currency
                    for header in reader.fieldnames:
                        if header.lower().startswith("currency (") and header.endswith(")"):
                            candidate = header[10:-1].upper()
                            if candidate in CURRENCIES:
                                file_currency = candidate
                            break
                    with db_transaction.atomic():
                        imported = 0
                        for row_number, row in enumerate(reader, start=2):
                            data = {key: (row.get(key) or "").strip() for key in required}
                            account_name = (row.get("account") or "").strip()
                            if account_name:
                                matched_account = Account.objects.filter(name=account_name, owner=request.user).first()
                                if not matched_account:
                                    raise ValueError(f"Row {row_number}: unknown account '{account_name}'.")
                                data["account"] = str(matched_account.pk)
                            else:
                                data["account"] = ""
                            data["currency"] = file_currency
                            if not data["date"] and not data["description"]:
                                continue
                            form = TransactionForm(data, user=request.user)
                            if not form.is_valid():
                                raise ValueError(f"Row {row_number}: {form.errors.as_text()}")
                            entry = form.save(commit=False)
                            rates, fx_source, fx_effective_date = get_exchange_rates()
                            entry.original_amount = form.cleaned_data["amount"]
                            entry.currency = file_currency
                            entry.exchange_rate = usd_per_unit(file_currency, rates)
                            entry.amount = to_base_currency(
                                form.cleaned_data["amount"], file_currency, rates
                            )
                            entry.owner = request.user
                            entry.save()
                            create_audit_log(
                                request,
                                "import",
                                "Transaction",
                                f"{entry.description}",
                                {"source": {"before": None, "after": "CSV import"}},
                                object_id=entry.pk,
                            )
                            imported += 1
                    messages.success(
                        request,
                        ngettext(
                            "%(count)d transaction imported. Amounts were read in %(currency)s.",
                            "%(count)d transactions imported. Amounts were read in %(currency)s.",
                            imported,
                        ) % {"count": imported, "currency": file_currency},
                    )
                except (ValueError, UnicodeDecodeError, csv.Error) as error:
                    messages.error(request, str(error))
            return _redirect_current_page(request)
        if action == "account":
            item_id = request.POST.get("item_id")
            instance = get_object_or_404(Account, pk=item_id, owner=request.user) if item_id else None
            before_values = model_values(instance) if instance else None
            form = AccountForm(request.POST, instance=instance)
            if form.is_valid():
                account = form.save(commit=False)
                rates, fx_source, fx_effective_date = get_exchange_rates()
                account.opening_balance = to_base_currency(
                    form.cleaned_data["opening_balance"], form.cleaned_data["currency"], rates
                )
                account.owner = request.user
                account.save()
                create_audit_log(
                    request,
                    "update" if item_id else "create",
                    "Account",
                    account.name,
                    model_changes(before_values, model_values(account)),
                    object_id=account.pk,
                )
                messages.success(request, _("Account updated.") if item_id else _("Account added."))
                return _redirect_current_page(request)
            return render_dashboard(request, today, currency, account_form=form, open_form="account-form")
        if action == "transfer":
            item_id = request.POST.get("item_id")
            instance = get_object_or_404(Transfer, pk=item_id, owner=request.user) if item_id else None
            before_values = model_values(instance) if instance else None
            form = TransferForm(request.POST, instance=instance, user=request.user)
            if form.is_valid():
                transfer = form.save(commit=False)
                input_currency = form.cleaned_data["currency"] or currency
                rates, fx_source, fx_effective_date = get_exchange_rates()
                transfer.original_amount = form.cleaned_data["amount"]
                transfer.currency = input_currency
                transfer.exchange_rate = usd_per_unit(input_currency, rates)
                transfer.amount = to_base_currency(
                    form.cleaned_data["amount"], input_currency, rates
                )
                transfer.owner = request.user
                transfer.save()
                create_audit_log(
                    request,
                    "update" if item_id else "create",
                    "Transfer",
                    f"{transfer.source.name} → {transfer.destination.name}",
                    model_changes(before_values, model_values(transfer)),
                    object_id=transfer.pk,
                )
                messages.success(request, _("Transfer updated.") if item_id else _("Transfer recorded."))
                return _redirect_current_page(request)
            return render_dashboard(request, today, currency, transfer_form=form, open_form="transfer-form")
        if action == "budget":
            item_id = request.POST.get("item_id")
            instance = get_object_or_404(Budget, pk=item_id, owner=request.user) if item_id else None
            before_values = model_values(instance) if instance else None
            existing_categories = set(Budget.objects.filter(owner=request.user).values_list("category", flat=True))
            available = [
                value for value, _ in EXPENSE_CATEGORY_CHOICES if value not in existing_categories
            ]
            if instance:
                available.append(instance.category)
            form = BudgetForm(request.POST, instance=instance, available_categories=available)
            if form.is_valid():
                budget = form.save(commit=False)
                budget.monthly_limit = to_base_currency(
                    form.cleaned_data["monthly_limit"], currency
                )
                budget.owner = request.user
                budget.save()
                create_audit_log(
                    request,
                    "update" if item_id else "create",
                    "Budget",
                    f"{budget.category} budget",
                    model_changes(before_values, model_values(budget)),
                    object_id=budget.pk,
                )
                messages.success(request, _("Monthly budget updated.") if item_id else _("Monthly budget added."))
                return _redirect_current_page(request)
            return render_dashboard(request, today, currency, budget_form=form, open_form="budget-form")
        if action == "goal":
            item_id = request.POST.get("item_id")
            instance = get_object_or_404(SavingsGoal, pk=item_id, owner=request.user) if item_id else None
            before_values = model_values(instance) if instance else None
            form = SavingsGoalForm(request.POST, instance=instance)
            if form.is_valid():
                goal = form.save(commit=False)
                goal.target = to_base_currency(form.cleaned_data["target"], currency)
                goal.saved = to_base_currency(form.cleaned_data["saved"], currency)
                monthly_contribution = form.cleaned_data["monthly_contribution"]
                goal.monthly_contribution = (
                    to_base_currency(monthly_contribution, currency)
                    if monthly_contribution is not None
                    else None
                )
                goal.owner = request.user
                goal.save()
                create_audit_log(
                    request,
                    "update" if item_id else "create",
                    "Savings goal",
                    goal.name,
                    model_changes(before_values, model_values(goal)),
                    object_id=goal.pk,
                )
                messages.success(request, _("Savings goal updated.") if item_id else _("Savings goal created."))
                return _redirect_current_page(request)
            return render_dashboard(request, today, currency, goal_form=form, open_form="goal-form")
        if action == "recurring":
            item_id = request.POST.get("item_id")
            instance = get_object_or_404(RecurringPayment, pk=item_id, owner=request.user) if item_id else None
            before_values = model_values(instance) if instance else None
            form = RecurringPaymentForm(request.POST, instance=instance, user=request.user)
            if form.is_valid():
                recurring = form.save(commit=False)
                input_currency = form.cleaned_data["currency"] or currency
                rates, fx_source, fx_effective_date = get_exchange_rates()
                recurring.original_amount = form.cleaned_data["amount"]
                recurring.currency = input_currency
                recurring.exchange_rate = usd_per_unit(input_currency, rates)
                recurring.amount = to_base_currency(
                    form.cleaned_data["amount"], input_currency, rates
                )
                recurring.owner = request.user
                recurring.save()
                create_audit_log(
                    request,
                    "update" if item_id else "create",
                    "Recurring item",
                    recurring.name,
                    model_changes(before_values, model_values(recurring)),
                    object_id=recurring.pk,
                )
                messages.success(request, _("Regular payment updated.") if item_id else _("Regular payment added."))
                return _redirect_current_page(request)
            return render_dashboard(request, today, currency, recurring_form=form, open_form="recurring-form")
        if action == "planned_transaction":
            item_id = request.POST.get("item_id")
            instance = get_object_or_404(PlannedTransaction, pk=item_id, owner=request.user) if item_id else None
            before_values = model_values(instance) if instance else None
            form = PlannedTransactionForm(request.POST, instance=instance, user=request.user)
            if form.is_valid():
                planned = form.save(commit=False)
                input_currency = form.cleaned_data["currency"] or currency
                rates, fx_source, fx_effective_date = get_exchange_rates()
                planned.original_amount = form.cleaned_data["amount"]
                planned.currency = input_currency
                planned.exchange_rate = usd_per_unit(input_currency, rates)
                planned.amount = to_base_currency(
                    form.cleaned_data["amount"], input_currency, rates
                )
                planned.owner = request.user
                planned.save()
                create_audit_log(
                    request,
                    "update" if item_id else "create",
                    "Planned transaction",
                    planned.description,
                    model_changes(before_values, model_values(planned)),
                    object_id=planned.pk,
                )
                messages.success(request, _("Planned transaction updated.") if item_id else _("Planned transaction added."))
                return _redirect_current_page(request)
            return render_dashboard(
                request, today, currency, planned_form=form, open_form="planned-form"
            )
        if action == "record_recurring":
            item = get_object_or_404(RecurringPayment, pk=request.POST.get("item_id"), owner=request.user)
            recurring_before = model_values(item)
            with db_transaction.atomic():
                transaction = Transaction.objects.create(
                    description=item.name[:60], amount=item.amount, kind=item.kind,
                    category=item.category, date=today, account=item.account,
                    owner=request.user, currency=item.currency,
                    original_amount=item.original_amount, exchange_rate=item.exchange_rate,
                )
                item.next_date = next_occurrence(max(item.next_date, today), item.frequency)
                item.save(update_fields=["next_date"])
            create_audit_log(
                request,
                "update",
                "Recurring item",
                f"{item.name} next date updated",
                model_changes(recurring_before, model_values(item)),
                object_id=item.pk,
            )
            create_audit_log(
                request,
                "create",
                "Transaction",
                f"{transaction.description} from recurring item",
                model_changes(None, model_values(transaction)),
                object_id=transaction.pk,
            )
            messages.success(request, _("%(name)s was recorded as a transaction.") % {"name": item.name})
            return _redirect_current_page(request)
        if action == "record_planned_transaction":
            item = get_object_or_404(
                PlannedTransaction, pk=request.POST.get("item_id"), owner=request.user
            )
            planned_before = model_values(item)
            planned_id = item.pk
            planned_description = item.description
            with db_transaction.atomic():
                transaction = Transaction.objects.create(
                    description=item.description,
                    amount=item.amount,
                    kind=item.kind,
                    category=item.category,
                    date=item.date,
                    account=item.account,
                    owner=request.user,
                    currency=item.currency,
                    original_amount=item.original_amount or item.amount,
                    exchange_rate=item.exchange_rate,
                )
                item.delete()
            create_audit_log(
                request,
                "delete",
                "Planned transaction",
                planned_description,
                model_changes(planned_before, None),
                object_id=planned_id,
            )
            create_audit_log(
                request,
                "create",
                "Transaction",
                f"{transaction.description} from planned transaction",
                model_changes(None, model_values(transaction)),
                object_id=transaction.pk,
            )
            messages.success(
                request,
                _("%(description)s was recorded as a transaction.") % {"description": item.description},
            )
            return _redirect_current_page(request)
        if action == "add_savings":
            goal = get_object_or_404(SavingsGoal, pk=request.POST.get("goal_id"), owner=request.user)
            form = AddSavingsForm(request.POST, user=request.user)
            if form.is_valid():
                input_currency = form.cleaned_data["currency"]
                rates, fx_source, fx_effective_date = get_exchange_rates()
                original_amount = form.cleaned_data["amount"]
                transfer = Transfer(
                    source=form.cleaned_data["source"],
                    destination=form.cleaned_data["destination"],
                    amount=to_base_currency(original_amount, input_currency, rates),
                    date=form.cleaned_data["date"],
                    owner=request.user,
                    currency=input_currency,
                    original_amount=original_amount,
                    exchange_rate=usd_per_unit(input_currency, rates),
                    savings_goal=goal,
                )
                transfer.full_clean()
                with db_transaction.atomic():
                    transfer.save()
                    goal.saved += transfer.amount
                    goal.save(update_fields=["saved"])
                create_audit_log(
                    request,
                    "create",
                    "Savings transfer",
                    f"{original_amount} added to {goal.name}",
                    model_changes(None, model_values(transfer)),
                    object_id=transfer.pk,
                )
                messages.success(request, _("Savings added to %(goal)s.") % {"goal": goal.name})
                return _redirect_current_page(request)
            return render_dashboard(
                request,
                today,
                currency,
                savings_form=form,
                open_form=f"goal-form-{goal.pk}",
                savings_goal_id=goal.pk,
            )
        if action in {
            "delete_transaction", "delete_account", "delete_transfer", "delete_budget", "delete_goal",
            "delete_recurring", "delete_planned_transaction",
        }:
            delete_map = {
                "delete_transaction": (Transaction, "Transaction", _("Transaction deleted.")),
                "delete_account": (Account, "Account", _("Account deleted.")),
                "delete_transfer": (Transfer, "Transfer", _("Transfer deleted.")),
                "delete_budget": (Budget, "Budget", _("Budget deleted.")),
                "delete_goal": (SavingsGoal, "Savings goal", _("Savings goal deleted.")),
                "delete_recurring": (RecurringPayment, "Recurring item", _("Regular payment deleted.")),
                "delete_planned_transaction": (PlannedTransaction, "Planned transaction", _("Planned transaction deleted.")),
            }
            model, object_type, success_message = delete_map[action]
            item = get_object_or_404(model, pk=request.POST.get("item_id"), owner=request.user)
            before_values = model_values(item)
            item_id = item.pk
            description = getattr(item, "description", None) or getattr(item, "name", None) or getattr(item, "category", object_type)
            item.delete()
            create_audit_log(
                request,
                "delete",
                object_type,
                str(description),
                model_changes(before_values, None),
                object_id=item_id,
            )
            messages.success(request, success_message)
            return _redirect_current_page(request)
        messages.error(request, _("That action is not available."))
        return _redirect_current_page(request)

    return render_dashboard(request, today, currency)


def render_dashboard(
    request,
    today,
    currency,
    transaction_form=None,
    budget_form=None,
    goal_form=None,
    recurring_form=None,
    savings_form=None,
    account_form=None,
    transfer_form=None,
    planned_form=None,
    open_form="",
    savings_goal_id=None,
):
    rates, fx_source, fx_effective_date = get_exchange_rates()
    requested_period = request.GET.get("period")
    if requested_period is None and _current_page(request) == "transactions":
        requested_period = "all"
    requested_period = requested_period or "month"
    period = requested_period if requested_period in dict(PERIOD_CHOICES) else "month"
    period_date = parse_date(request.GET.get("period_date", "")) or today
    period_start, period_end, period_label = _period_range(period, period_date)

    period_transactions = Transaction.objects.filter(owner=request.user)
    if period_start:
        period_transactions = period_transactions.filter(date__gte=period_start, date__lte=period_end)

    editing_transaction = None
    if not transaction_form and request.GET.get("edit_transaction"):
        editing_transaction = get_object_or_404(Transaction, pk=request.GET["edit_transaction"], owner=request.user)
        transaction_form = TransactionForm(
            instance=editing_transaction,
            initial={
                "amount": editing_transaction.original_amount or editing_transaction.amount,
                "currency": editing_transaction.currency,
            },
            user=request.user,
        )
        open_form = "transaction-form"
    if not account_form and request.GET.get("edit_account"):
        editing_account = get_object_or_404(Account, pk=request.GET["edit_account"], owner=request.user)
        account_form = AccountForm(
            instance=editing_account,
            initial={
                "opening_balance": convert_currency(editing_account.opening_balance, editing_account.currency, rates),
                "currency": editing_account.currency,
            },
        )
        open_form = "account-form"
    if not transfer_form and request.GET.get("edit_transfer"):
        editing_transfer = get_object_or_404(Transfer, pk=request.GET["edit_transfer"], owner=request.user)
        transfer_form = TransferForm(
            instance=editing_transfer,
            initial={
                "amount": editing_transfer.original_amount or editing_transfer.amount,
                "currency": editing_transfer.currency,
            },
            user=request.user,
        )
        open_form = "transfer-form"
    if not budget_form and request.GET.get("edit_budget"):
        editing_budget = get_object_or_404(Budget, pk=request.GET["edit_budget"], owner=request.user)
        available = [value for value, _ in EXPENSE_CATEGORY_CHOICES]
        budget_form = BudgetForm(
            instance=editing_budget,
            initial={"monthly_limit": convert_currency(editing_budget.monthly_limit, currency, rates)},
            available_categories=available,
        )
        open_form = "budget-form"
    if not goal_form and request.GET.get("edit_goal"):
        editing_goal = get_object_or_404(SavingsGoal, pk=request.GET["edit_goal"], owner=request.user)
        goal_form = SavingsGoalForm(
            instance=editing_goal,
            initial={
                "target": convert_currency(editing_goal.target, currency, rates),
                "saved": convert_currency(editing_goal.saved, currency, rates),
                "monthly_contribution": (
                    convert_currency(editing_goal.monthly_contribution, currency, rates)
                    if editing_goal.monthly_contribution is not None
                    else None
                ),
            },
        )
        open_form = "goal-form"
    if not recurring_form and request.GET.get("edit_recurring"):
        editing_recurring = get_object_or_404(RecurringPayment, pk=request.GET["edit_recurring"], owner=request.user)
        recurring_form = RecurringPaymentForm(
            instance=editing_recurring,
            initial={
                "amount": editing_recurring.original_amount or editing_recurring.amount,
                "currency": editing_recurring.currency,
            },
            user=request.user,
        )
        open_form = "recurring-form"
    if not planned_form and request.GET.get("edit_planned"):
        editing_planned = get_object_or_404(PlannedTransaction, pk=request.GET["edit_planned"], owner=request.user)
        planned_form = PlannedTransactionForm(
            instance=editing_planned,
            initial={
                "amount": editing_planned.original_amount or editing_planned.amount,
                "currency": editing_planned.currency,
            },
            user=request.user,
        )
        open_form = "planned-form"
    month_transactions = Transaction.objects.filter(owner=request.user, date__year=today.year, date__month=today.month)
    totals = period_transactions.aggregate(
        income=Sum("amount", filter=Q(kind=Transaction.Kind.INCOME)),
        expenses=Sum("amount", filter=Q(kind=Transaction.Kind.EXPENSE)),
    )
    income = totals["income"] or Decimal("0.00")
    expenses = totals["expenses"] or Decimal("0.00")

    spend_by_category = {
        row["category"]: row["total"]
        for row in month_transactions.filter(kind=Transaction.Kind.EXPENSE)
        .values("category")
        .annotate(total=Sum("amount"))
    }
    period_spend_by_category = {
        row["category"]: row["total"]
        for row in period_transactions.filter(kind=Transaction.Kind.EXPENSE)
        .values("category")
        .annotate(total=Sum("amount"))
    }
    budget_items = []
    current_month = date(today.year, today.month, 1)
    reminders = []
    for budget in Budget.objects.filter(owner=request.user):
        rollover = Decimal("0.00")
        created_date = timezone.localtime(budget.created_at).date()
        budget_month = date(created_date.year, created_date.month, 1)
        while budget_month < current_month:
            next_month = date(
                budget_month.year + (budget_month.month == 12),
                budget_month.month % 12 + 1,
                1,
            )
            previous_spending = (
                Transaction.objects.filter(
                    owner=request.user,
                    category=budget.category,
                    kind=Transaction.Kind.EXPENSE,
                    date__gte=budget_month,
                    date__lt=next_month,
                ).aggregate(total=Sum("amount"))["total"]
                or Decimal("0.00")
            )
            rollover = max(budget.monthly_limit + rollover - previous_spending, Decimal("0.00"))
            budget_month = next_month
        spent = spend_by_category.get(budget.category, Decimal("0.00"))
        available = budget.monthly_limit + rollover
        percentage = min(float(spent / available * 100), 100) if available else 0
        if spent > available:
            reminders.append(
                {"kind": "warning", "message": f"{budget.category} is over budget this month."}
            )
        elif available and spent / available >= Decimal("0.9"):
            reminders.append(
                {"kind": "notice", "message": f"{budget.category} has less than 10% of its budget left."}
            )
        budget_items.append(
            {
                "budget": budget,
                "display_limit": convert_currency(budget.monthly_limit, currency, rates),
                "rollover": convert_currency(rollover, currency, rates),
                "available": convert_currency(available, currency, rates),
                "spent": convert_currency(spent, currency, rates),
                "period_spent": convert_currency(
                    period_spend_by_category.get(budget.category, Decimal("0.00")), currency, rates
                ),
                "remaining": convert_currency(
                    max(available - spent, Decimal("0.00")), currency, rates
                ),
                "percentage": percentage,
                "over_budget": spent > available,
            }
        )

    transaction_query = Transaction.objects.filter(owner=request.user).select_related("account")
    if period_start:
        transaction_query = transaction_query.filter(date__gte=period_start, date__lte=period_end)
    search = request.GET.get("q", "").strip()
    kind_filter = request.GET.get("kind", "")
    date_from = request.GET.get("date_from", "")
    date_to = request.GET.get("date_to", "")
    try:
        parsed_from = date.fromisoformat(date_from) if date_from else None
    except ValueError:
        parsed_from, date_from = None, ""
    try:
        parsed_to = date.fromisoformat(date_to) if date_to else None
    except ValueError:
        parsed_to, date_to = None, ""
    if search:
        transaction_query = transaction_query.filter(Q(description__icontains=search) | Q(category__icontains=search) | Q(account__name__icontains=search))
    if kind_filter in {Transaction.Kind.INCOME, Transaction.Kind.EXPENSE}:
        transaction_query = transaction_query.filter(kind=kind_filter)
    if parsed_from:
        transaction_query = transaction_query.filter(date__gte=parsed_from)
    if parsed_to:
        transaction_query = transaction_query.filter(date__lte=parsed_to)
    transactions = list(transaction_query[:50])
    for transaction in transactions:
        transaction.display_amount = convert_currency(transaction.amount, currency, rates)

    accounts = list(Account.objects.filter(owner=request.user))
    transfer_items = list(
        Transfer.objects.filter(owner=request.user)
        .select_related("source", "destination", "savings_goal")[:8]
    )
    # Aggregate account activity in batches so dashboard query count stays flat as accounts grow.
    account_ids = [account.pk for account in accounts]
    activity = {
        row["account"]: row
        for row in Transaction.objects.filter(
            owner=request.user, account_id__in=account_ids, date__lte=today
        ).values("account").annotate(
            income=Sum("amount", filter=Q(kind=Transaction.Kind.INCOME)),
            expenses=Sum("amount", filter=Q(kind=Transaction.Kind.EXPENSE)),
        )
    }
    sent_by_account = dict(
        Transfer.objects.filter(
            owner=request.user, source_id__in=account_ids, date__lte=today
        ).values_list("source_id").annotate(total=Sum("amount"))
    )
    received_by_account = dict(
        Transfer.objects.filter(
            owner=request.user, destination_id__in=account_ids, date__lte=today
        ).values_list("destination_id").annotate(total=Sum("amount"))
    )
    zero = Decimal("0.00")
    for account in accounts:
        posted = activity.get(account.pk, {})
        account_income = posted.get("income") or zero
        account_expenses = posted.get("expenses") or zero
        sent = sent_by_account.get(account.pk) or zero
        received = received_by_account.get(account.pk) or zero
        # Cards and loans represent amounts owed, so their activity increases liabilities.
        if account.kind in {Account.Kind.CARD, Account.Kind.LOAN}:
            balance = account.opening_balance + account_expenses - account_income + sent - received
        else:
            balance = account.opening_balance + account_income - account_expenses - sent + received
        account.balance = balance
        account.display_balance = convert_currency(balance, account.currency, rates)
        account.currency_symbol = CURRENCIES.get(account.currency, "$")
    for transfer in transfer_items:
        transfer.display_amount = convert_currency(transfer.amount, currency, rates)

    goal_contributions = Transfer.objects.filter(owner=request.user, savings_goal__isnull=False)
    if period_start:
        goal_contributions = goal_contributions.filter(date__gte=period_start, date__lte=period_end)
    contributions_by_goal = {
        row["savings_goal_id"]: row["total"]
        for row in goal_contributions.values("savings_goal_id").annotate(total=Sum("amount"))
    }
    goals = list(SavingsGoal.objects.filter(owner=request.user))
    for goal in goals:
        goal.display_saved = convert_currency(goal.saved, currency, rates)
        goal.display_target = convert_currency(goal.target, currency, rates)
        goal.display_monthly_contribution = (
            convert_currency(goal.monthly_contribution, currency, rates)
            if goal.monthly_contribution is not None
            else None
        )
        goal.period_contributions = convert_currency(
            contributions_by_goal.get(goal.pk, Decimal("0.00")), currency, rates
        )
        goal.monthly_needed = None
        if goal.target_date and goal.target > goal.saved:
            months_left = max(1, (goal.target_date.year - today.year) * 12 + goal.target_date.month - today.month)
            goal.monthly_needed = convert_currency(
                (goal.target - goal.saved) / months_left, currency, rates
            )
        goal.past_due = bool(goal.target_date and goal.target_date < today and goal.saved < goal.target)

    recurring_items = list(RecurringPayment.objects.filter(owner=request.user))
    for item in recurring_items:
        item.display_amount = convert_currency(item.amount, currency, rates)
        item.due_soon = item.next_date <= today + timedelta(days=7)
        if item.due_soon:
            reminders.append(
                {
                    "kind": "notice",
                    "message": f"{item.name} is due {item.next_date.strftime('%b %d').replace(' 0', ' ')}.",
                }
            )

    all_planned_items = list(
        PlannedTransaction.objects.filter(owner=request.user, date__gte=today)
        .select_related("account")
    )
    planned_items = all_planned_items[:50]
    for item in planned_items:
        item.display_amount = convert_currency(item.amount, currency, rates)

    # Match chart granularity to the selected range; all-time data is grouped yearly below.
    if period == "day":
        chart_buckets = [(period_start, period_end, date_format(period_start, "SHORT_DATE_FORMAT"))]
    elif period == "week":
        chart_buckets = [
            (period_start + timedelta(days=offset), period_start + timedelta(days=offset),
             date_format(period_start + timedelta(days=offset), "D"))
            for offset in range(7)
        ]
    elif period == "month":
        chart_buckets = []
        bucket_start = period_start
        while bucket_start <= period_end:
            bucket_end = min(bucket_start + timedelta(days=6), period_end)
            chart_buckets.append((bucket_start, bucket_end, f"Week {len(chart_buckets) + 1}"))
            bucket_start = bucket_end + timedelta(days=1)
    elif period in {"quarter", "year"}:
        chart_buckets = []
        bucket_start = period_start
        while bucket_start <= period_end:
            next_month = date(bucket_start.year + (bucket_start.month == 12), bucket_start.month % 12 + 1, 1)
            bucket_end = next_month - timedelta(days=1)
            chart_buckets.append((bucket_start, bucket_end, date_format(bucket_start, "YEAR_MONTH_FORMAT")))
            bucket_start = next_month
    else:
        chart_buckets = []

    month_series = []
    if period == "all":
        # Group all recorded dates by year without issuing one query per year.
        yearly_data = Transaction.objects.filter(owner=request.user).annotate(
            year=ExtractYear("date")
        ).values("year").annotate(
            income=Sum("amount", filter=Q(kind=Transaction.Kind.INCOME)),
            expenses=Sum("amount", filter=Q(kind=Transaction.Kind.EXPENSE)),
        ).order_by("year")
        for row in yearly_data:
            year_income = row["income"] or Decimal("0")
            year_expenses = row["expenses"] or Decimal("0")
            month_series.append({
                "label": str(row["year"]),
                "income": convert_currency(year_income, currency, rates),
                "expenses": convert_currency(year_expenses, currency, rates),
                "net": convert_currency(year_income - year_expenses, currency, rates),
            })
    else:
        daily_data = Transaction.objects.filter(
            owner=request.user,
            date__gte=period_start,
            date__lte=period_end,
        ).values("date").annotate(
            income=Sum("amount", filter=Q(kind=Transaction.Kind.INCOME)),
            expenses=Sum("amount", filter=Q(kind=Transaction.Kind.EXPENSE)),
        )
        bucket_totals = [
            {"income": Decimal("0"), "expenses": Decimal("0")}
            for _ in chart_buckets
        ]
        for row in daily_data:
            for index, (bucket_start, bucket_end, _) in enumerate(chart_buckets):
                if bucket_start <= row["date"] <= bucket_end:
                    bucket_totals[index]["income"] += row["income"] or Decimal("0")
                    bucket_totals[index]["expenses"] += row["expenses"] or Decimal("0")
                    break

        for (_, _, bucket_label), bucket_data in zip(chart_buckets, bucket_totals):
            bucket_income = bucket_data["income"]
            bucket_expenses = bucket_data["expenses"]
            month_series.append({
                "label": bucket_label,
                "income": convert_currency(bucket_income, currency, rates),
                "expenses": convert_currency(bucket_expenses, currency, rates),
                "net": convert_currency(bucket_income - bucket_expenses, currency, rates),
            })
    monthly_chart_scale = max(
        (max(item["income"], item["expenses"]) for item in month_series),
        default=Decimal("0"),
    )
    for item in month_series:
        item["income_chart_height"] = (
            float(item["income"] / monthly_chart_scale * 100) if monthly_chart_scale else 0
        )
        item["expenses_chart_height"] = (
            float(item["expenses"] / monthly_chart_scale * 100) if monthly_chart_scale else 0
        )
    category_report = [
        {"category": row["category"], "amount": convert_currency(row["total"], currency, rates)}
        for row in period_transactions.filter(kind=Transaction.Kind.EXPENSE)
        .values("category").annotate(total=Sum("amount")).order_by("-total")
    ]
    category_colors = [
        "#71a282", "#8a9fc1", "#d4a36a", "#7dabb0",
        "#ce8c8c", "#a48cc2", "#d78c68", "#a1a99d",
    ]
    category_total = sum((item["amount"] for item in category_report), Decimal("0"))
    pie_angle = -90.0
    category_chart_scale = max(
        (item["amount"] for item in category_report), default=Decimal("0")
    )
    for index, item in enumerate(category_report):
        item["chart_width"] = (
            float(item["amount"] / category_chart_scale * 100) if category_chart_scale else 0
        )
        item["chart_color"] = category_colors[index % len(category_colors)]
        item["pie_full_circle"] = len(category_report) == 1
        item["share_percent"] = (
            float(item["amount"] / category_total * 100) if category_total else 0
        )
        if len(category_report) > 1 and category_total:
            sweep = float(item["amount"] / category_total) * 360
            end_angle = pie_angle + sweep
            start_x = 120 + 100 * math.cos(math.radians(pie_angle))
            start_y = 120 + 100 * math.sin(math.radians(pie_angle))
            end_x = 120 + 100 * math.cos(math.radians(end_angle))
            end_y = 120 + 100 * math.sin(math.radians(end_angle))
            large_arc = 1 if sweep > 180 else 0
            item["pie_path"] = (
                f"M 120 120 L {start_x:.3f} {start_y:.3f} "
                f"A 100 100 0 {large_arc} 1 {end_x:.3f} {end_y:.3f} Z"
            )
            pie_angle = end_angle
    net_worth = Decimal("0.00")
    for account in accounts:
        net_worth += -account.balance if account.kind in {Account.Kind.CARD, Account.Kind.LOAN} else account.balance

    forecast_series = []
    forecast_end = today + timedelta(days=30)
    projected_30_day_net = Decimal("0.00")
    projected_balance = net_worth
    for offset in range(12):
        month_index = today.year * 12 + today.month - 1 + offset
        year, month = month_index // 12, month_index % 12 + 1
        month_start = date(year, month, 1)
        month_end = date(year, month, calendar.monthrange(year, month)[1])
        period_start = max(today, month_start)
        flow = Decimal("0.00")
        for item in recurring_items:
            due = item.next_date
            while due < period_start:
                due = next_occurrence(due, item.frequency)
            while due <= month_end:
                flow += item.amount if item.kind == Transaction.Kind.INCOME else -item.amount
                if due <= forecast_end:
                    projected_30_day_net += (
                        item.amount if item.kind == Transaction.Kind.INCOME else -item.amount
                    )
                due = next_occurrence(due, item.frequency)
        planned_for_period = [
            item for item in all_planned_items if period_start <= item.date <= month_end
        ]
        for item in planned_for_period:
            flow += item.amount if item.kind == Transaction.Kind.INCOME else -item.amount
            if item.date <= forecast_end:
                projected_30_day_net += (
                    item.amount if item.kind == Transaction.Kind.INCOME else -item.amount
                )
        projected_balance += flow
        forecast_series.append(
            {
                "label": date_format(date(year, month, 1), "YEAR_MONTH_FORMAT"),
                "recurring_and_planned_net": convert_currency(flow, currency, rates),
                "projected_net_worth": convert_currency(projected_balance, currency, rates),
            }
        )
    forecast_values = [item["projected_net_worth"] for item in forecast_series]
    forecast_min = min(forecast_values, default=Decimal("0"))
    forecast_max = max(forecast_values, default=Decimal("0"))
    forecast_span = forecast_max - forecast_min
    for index, item in enumerate(forecast_series):
        item["chart_x"] = round(40 + index * 640 / max(len(forecast_series) - 1, 1), 2)
        item["chart_y"] = round(
            220 - float((item["projected_net_worth"] - forecast_min) / forecast_span * 180)
            if forecast_span else 130,
            2,
        )
        flow = item["recurring_and_planned_net"]
        item["flow_chart_height"] = (
            float(abs(flow) / max((abs(row["recurring_and_planned_net"]) for row in forecast_series), default=Decimal("0")) * 100)
            if any(row["recurring_and_planned_net"] for row in forecast_series) else 0
        )
        item["flow_is_positive"] = flow >= 0

    NetWorthSnapshot.objects.update_or_create(
        owner=request.user,
        date=today,
        defaults={"amount": net_worth},
    )
    net_worth_history = [
        {
            "date": snapshot.date,
            "amount": convert_currency(snapshot.amount, currency, rates),
        }
        for snapshot in NetWorthSnapshot.objects.filter(
            owner=request.user, date__gte=today - timedelta(days=365)
        )
    ]
    history_count = len(net_worth_history)
    if history_count > 30:
        sample_indices = sorted({round(index * (history_count - 1) / 29) for index in range(30)})
        net_worth_chart = [net_worth_history[index] for index in sample_indices]
    else:
        net_worth_chart = net_worth_history
    history_values = [item["amount"] for item in net_worth_chart]
    history_min = min(history_values, default=Decimal("0"))
    history_max = max(history_values, default=Decimal("0"))
    history_span = history_max - history_min
    for index, item in enumerate(net_worth_chart):
        item["chart_x"] = round(40 + index * 640 / max(len(net_worth_chart) - 1, 1), 2)
        item["chart_y"] = round(
            220 - float((item["amount"] - history_min) / history_span * 180)
            if history_span else 130,
            2,
        )

    existing_categories = set(Budget.objects.filter(owner=request.user).values_list("category", flat=True))
    available_categories = [
        value for value, _ in EXPENSE_CATEGORY_CHOICES if value not in existing_categories
    ]
    context = {
        "today": today,
        "period": period,
        "period_date": period_date,
        "period_start": period_start,
        "period_end": period_end,
        "period_label": period_label,
        "period_choices": PERIOD_CHOICES,
        "currency": currency,
        "currency_symbol": CURRENCIES.get(currency, "$"),
        "currencies": CURRENCIES.items(),
        "fx_source": fx_source,
        "fx_effective_date": fx_effective_date,
        "rates": rates,
        "income": convert_currency(income, currency, rates),
        "expenses": convert_currency(expenses, currency, rates),
        "net_cash_flow": convert_currency(income - expenses, currency, rates),
        "transactions": transactions,
        "search": search,
        "kind_filter": kind_filter,
        "date_from": date_from,
        "date_to": date_to,
        "accounts": accounts,
        "transfer_items": transfer_items,
        "account_form": account_form or AccountForm(initial={"opening_balance": Decimal("0.00"), "currency": currency}),
        "transfer_form": transfer_form or TransferForm(initial={"date": today, "currency": currency}, user=request.user),
        "budget_items": budget_items,
        "goals": goals,
        "recurring_items": recurring_items,
        "planned_items": planned_items,
        "month_series": month_series,
        "category_report": category_report,
        "forecast_series": forecast_series,
        "forecast_range_min": forecast_min,
        "forecast_range_max": forecast_max,
        "net_worth_history": net_worth_history,
        "net_worth_chart": net_worth_chart,
        "history_range_min": history_min,
        "history_range_max": history_max,
        "net_worth": convert_currency(net_worth, currency, rates),
        "unassigned_transaction_count": Transaction.objects.filter(owner=request.user, account__isnull=True).count(),
        "projected_30_day_net": convert_currency(projected_30_day_net, currency, rates),
        "reminders": reminders,
        "available_categories": available_categories,
        "transaction_form": transaction_form or TransactionForm(initial={"date": today, "currency": currency}, user=request.user),
        "budget_form": budget_form or BudgetForm(available_categories=available_categories),
        "goal_form": goal_form or SavingsGoalForm(initial={"saved": Decimal("0.00")}),
        "recurring_form": recurring_form or RecurringPaymentForm(initial={"next_date": today, "currency": currency}, user=request.user),
        "planned_form": planned_form or PlannedTransactionForm(initial={"date": today, "currency": currency}, user=request.user),
        "savings_form": savings_form or AddSavingsForm(
            user=request.user, initial={"date": today, "currency": currency}
        ),
        "open_form": open_form,
        "savings_goal_id": savings_goal_id,
        "active_page": _current_page(request),
        "page_title": PAGE_TITLES[_current_page(request)],
    }
    return render(request, PAGE_TEMPLATES[_current_page(request)], context)
