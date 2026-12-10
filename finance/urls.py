from django.urls import path
from django.contrib.auth import views as auth_views
from django.urls import reverse_lazy

from . import views


app_name = "finance"

urlpatterns = [
    path("accounts/login/", auth_views.LoginView.as_view(template_name="registration/login.html", redirect_authenticated_user=True), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("accounts/register/", views.register, name="register"),
    path("accounts/password-reset/", auth_views.PasswordResetView.as_view(template_name="registration/password_reset_form.html", email_template_name="registration/password_reset_email.html", subject_template_name="registration/password_reset_subject.txt", success_url=reverse_lazy("finance:password_reset_done")), name="password_reset"),
    path("accounts/password-reset/done/", auth_views.PasswordResetDoneView.as_view(template_name="registration/password_reset_done.html"), name="password_reset_done"),
    path("accounts/reset/<uidb64>/<token>/", auth_views.PasswordResetConfirmView.as_view(template_name="registration/password_reset_confirm.html", success_url=reverse_lazy("finance:password_reset_complete")), name="password_reset_confirm"),
    path("accounts/reset/done/", auth_views.PasswordResetCompleteView.as_view(template_name="registration/password_reset_complete.html"), name="password_reset_complete"),
    path("settings/", views.account_settings, name="settings"),
    path("", views.dashboard, name="dashboard"),
    path("transactions/", views.dashboard, name="transactions"),
    path("budgets/", views.dashboard, name="budgets"),
    path("savings-goals/", views.dashboard, name="savings_goals"),
    path("reports/", views.dashboard, name="reports"),
    path("backups/", views.dashboard, name="backups"),
    path("activity/", views.audit_log, name="audit_log"),
    path("notifications/", views.notifications, name="notifications"),
    path("transactions/export.csv", views.export_transactions, name="export_transactions"),
    path("export/pdf/", views.export_pdf, name="export_pdf"),
    path("export/excel/", views.export_excel, name="export_excel"),
    path("backup/export.json", views.export_backup, name="export_backup"),
]
