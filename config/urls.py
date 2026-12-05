from django.conf import settings
from django.conf.urls.static import static
from django.urls import path

from app import views

urlpatterns = [
    path("", views.landing, name="landing"),
    path("user-portal/", views.user_portal, name="user-portal"),
    path("user-portal/application/<int:application_id>/", views.user_application_detail, name="user-application-detail"),
    path("user-portal/application/<int:application_id>/edit/", views.user_application_edit, name="user-application-edit"),
    path("application-request", views.assessment_form, name="assessment-form"),
    path("admin-login", views.admin_login, name="admin-login"),
    path("admin-landing", views.admin_landing, name="admin-landing"),
    path("admin-settings", views.admin_settings, name="admin-settings"),
    path("admin-application-detail/<int:application_id>/", views.admin_application_detail, name="admin_application_detail"),
    path("admin-application-detail/<int:application_id>/request-information/", views.admin_request_information, name="admin-request-information"),
    path("admin-review-app/<int:application_id>/", views.admin_review_app, name="admin_review_app"),
    path("admin-review-app/<int:application_id>/start/", views.admin_start_review, name="admin-start-review"),
    path("admin-review-app/<int:application_id>/status/", views.admin_assessment_status, name="admin-assessment-status"),
    path("admin-review-app/<int:application_id>/review-section/", views.admin_review_section, name="admin-review-section"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
