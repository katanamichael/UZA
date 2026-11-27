from django.contrib.auth import logout
from django.shortcuts import redirect

from .models import ActiveUserSession


class SingleActiveSessionMiddleware:
    """Invalidate older login sessions after a user signs in elsewhere."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            session_key = request.session.session_key
            if not session_key:
                logout(request)
                return redirect("finance:login")

            # Bind pre-existing sessions once after deploying this feature.
            active_session, _ = ActiveUserSession.objects.get_or_create(
                user_id=user.pk,
                defaults={"session_key": session_key},
            )
            if active_session.session_key != session_key:
                # logout() only clears this browser session; the newer session record remains.
                logout(request)
                return redirect("finance:login")

        return self.get_response(request)
