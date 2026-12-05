from functools import wraps

from django.shortcuts import redirect
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache

from .models import AdminPortalAuth


def admin_login_required(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        admin_id = request.session.get("admin_portal_id")
        if admin_id is None:
            return redirect("admin-login")

        admin = AdminPortalAuth.objects.filter(pk=admin_id).first()
        session_hash = request.session.get("admin_portal_hash", "")
        if admin is None or not constant_time_compare(
            session_hash, admin.get_session_auth_hash()
        ):
            request.session.flush()
            return redirect("admin-login")

        return view(request, *args, **kwargs)

    return never_cache(wrapped)
