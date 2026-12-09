from django.urls import path
from django.contrib.auth import views as auth_views

from . import views


app_name = "finance"

urlpatterns = [
    path("accounts/login/", auth_views.LoginView.as_view(template_name="registration/login.html", redirect_authenticated_user=True), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("accounts/register/", views.register, name="register"),
    path("", views.dashboard, name="dashboard"),
    path("transactions/", views.dashboard, name="transactions"),
    path("budgets/", views.dashboard, name="budgets"),
    path("savings-goals/", views.dashboard, name="savings_goals"),
    path("reports/", views.dashboard, name="reports"),
    path("backups/", views.dashboard, name="backups"),
    path("activity/", views.audit_log, name="audit_log"),
    path("transactions/export.csv", views.export_transactions, name="export_transactions"),
    path("export/pdf/", views.export_pdf, name="export_pdf"),
    path("export/excel/", views.export_excel, name="export_excel"),
    path("backup/export.json", views.export_backup, name="export_backup"),
]
