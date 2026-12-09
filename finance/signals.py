from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.dispatch import receiver

from .audit import create_audit_log
from .models import ActiveUserSession


@receiver(user_logged_in, dispatch_uid="finance.track_active_user_session")
def remember_active_session(sender, request, user, **kwargs):
    """Make the latest successful login the only session allowed for this user."""
    session_key = request.session.session_key if request is not None else None
    if session_key:
        ActiveUserSession.objects.update_or_create(
            user=user,
            defaults={"session_key": session_key},
        )
    create_audit_log(
        request,
        "login",
        "Session",
        "User signed in",
        owner=user,
        actor=user,
    )


@receiver(user_logged_out, dispatch_uid="finance.clear_logged_out_session")
def clear_active_session(sender, request, user, **kwargs):
    """Clear the pointer only when the logging-out session is still the active one."""
    session_key = request.session.session_key if request is not None else None
    if user is not None and session_key:
        ActiveUserSession.objects.filter(user=user, session_key=session_key).delete()
    create_audit_log(
        request,
        "logout",
        "Session",
        "User signed out",
        owner=user,
        actor=user,
    )
