import logging
from urllib.parse import unquote, urlsplit

from django.contrib import messages
from django.contrib.auth.hashers import check_password, make_password
from django.db import DatabaseError, transaction
from django.db.models import Case, CharField, F, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .decorators import *
from .forms import *
from .models import *
from .policy_vector_store import add_policy_to_vector_store, delete_policy
from .ai_assessments import RUNNING, _url, invalidate_assessment, start_assessment, submission_snapshot
from .assessment_schema import SECTION_TITLES

logger = logging.getLogger(__name__)


def landing(request):
    return render(request, "landing/landing.html")


@require_http_methods(["GET"])
def user_portal(request):
    applications = SubmittedApplications.objects.annotate(
        status_sort=Case(
            When(NeedsAdditionalInformation=True, isReviewed=False, then=Value("Needs Additional Information")),
            When(ActiveAssessment__Status="completed", isReviewed=False, then=Value("Ready for Final Review")),
            When(ReviewStarted=True, isReviewed=False, then=Value("Review Started")),
            When(isReviewed=False, then=Value("Pending Review")),
            When(Decision__isnull=True, then=Value("Reviewed")),
            When(Decision="", then=Value("Reviewed")),
            default=F("Decision"),
            output_field=CharField(),
        ),
    )
    applications, sort_columns = _sorted_applications(
        request,
        applications,
        [
            ("SubmitterName", "Requestor Name"),
            ("ApplicationName", "App Name"),
            ("SubmittedDateTime", "Submitted Date"),
            ("status_sort", "Status"),
        ],
        "SubmittedDateTime",
    )
    return render(request, "user/user_portal.html", {
        "applications": applications,
        "sort_columns": sort_columns,
        "information_requests": SubmittedApplications.objects.filter(
            NeedsAdditionalInformation=True,
            isReviewed=False,
        ).order_by("-SubmittedDateTime", "-id"),
    })


@require_http_methods(["GET"])
def user_application_detail(request, application_id):
    application = get_object_or_404(SubmittedApplications, pk=application_id)
    return render(request, "admin/admin_application_detail.html", {
        "application": application,
        "user_portal": True,
    })


@require_http_methods(["GET", "POST"])
@transaction.atomic
def user_application_edit(request, application_id):
    application = get_object_or_404(
        SubmittedApplications.objects.select_for_update(),
        pk=application_id,
        NeedsAdditionalInformation=True,
        isReviewed=False,
    )
    form = AssessmentUpdateForm(
        request.POST if request.method == "POST" else None,
        instance=application,
    )
    if request.method == "POST" and form.is_valid():
        updated_application = form.save(commit=False)
        invalidate_assessment(updated_application)
        updated_application.NeedsAdditionalInformation = False
        updated_application.SubmittedDateTime = timezone.now()
        try:
            updated_application.save(update_fields=[
                "Website", "DownloadLink", "ApplicationPurpose",
                "BusinessJustification", "Notes",
                "NeedsAdditionalInformation", "SubmittedDateTime",
                "ActiveAssessment", "ReviewStarted",
            ])
        except DatabaseError:
            logger.exception("Error resubmitting application %s", application_id)
            messages.error(request, "Could not save. Check that the database is running, then try again.")
        else:
            messages.success(request, "Application resubmitted.")
            return redirect("user-portal")
    return render(request, "user/user_application_edit.html", {
        "application": application,
        "form": form,
    })


@never_cache
@require_http_methods(["GET", "POST"])
def admin_login(request):
    form = AdminLoginForm(request.POST if request.method == "POST" else None)
    error = None
    if request.method == "POST":
        if form.is_valid():
            password = form.cleaned_data["password"]
            try:
                admin = AdminPortalAuth.objects.get(username=form.cleaned_data["username"])
            except (AdminPortalAuth.DoesNotExist, AdminPortalAuth.MultipleObjectsReturned):
                # Keep unknown usernames on the same password-hashing work path.
                make_password(password)
            else:
                if check_password(password, admin.password):
                    request.session.flush()
                    request.session["admin_portal_id"] = admin.pk
                    request.session["admin_portal_hash"] = admin.get_session_auth_hash()
                    return redirect("admin-landing")
        error = "incorrect username or password"
    return render(request, "admin/admin_login.html", {"form": form, "error": error})


def _sorted_applications(request, applications, columns, default_sort, query_prefix=""):
    sort_param = f"{query_prefix}sort"
    direction_param = f"{query_prefix}direction"
    sort = request.GET.get(sort_param, default_sort)
    if sort not in dict(columns):
        sort = default_sort
    direction = request.GET.get(direction_param, "desc")
    if direction not in ("asc", "desc"):
        direction = "desc"

    ordering = f"-{sort}" if direction == "desc" else sort
    applications = applications.order_by(ordering, "-id" if direction == "desc" else "id")

    sort_columns = []
    for field, label in columns:
        is_sorted = field == sort
        next_direction = "desc" if is_sorted and direction == "asc" else "asc"
        query = request.GET.copy()
        query[sort_param] = field
        query[direction_param] = next_direction
        sort_columns.append({
            "label": label,
            "query": query.urlencode(),
            "is_sorted": is_sorted,
            "aria_sort": "ascending" if direction == "asc" else "descending",
            "next_direction_label": "ascending" if next_direction == "asc" else "descending",
            "indicator": ("▲" if direction == "asc" else "▼") if is_sorted else "↕",
        })

    return applications, sort_columns


@admin_login_required
def admin_landing(request):
    common_columns = [
        ("SubmitterName", "Requestor Name"),
        ("SubmitterDepartment", "Department"),
        ("ApplicationName", "App Name"),
    ]
    unreviewed_applications, sort_columns = _sorted_applications(
        request,
        SubmittedApplications.objects.filter(isReviewed=False, NeedsAdditionalInformation=False, ReviewStarted=False),
        common_columns + [("SubmittedDateTime", "Submitted Date and Time")],
        "SubmittedDateTime",
    )
    started_applications, started_sort_columns = _sorted_applications(
        request,
        SubmittedApplications.objects.filter(isReviewed=False, NeedsAdditionalInformation=False, ReviewStarted=True).exclude(ActiveAssessment__Status="completed"),
        common_columns + [("SubmittedDateTime", "Submitted Date and Time")],
        "SubmittedDateTime",
        query_prefix="started_",
    )
    information_applications, information_sort_columns = _sorted_applications(
        request,
        SubmittedApplications.objects.filter(isReviewed=False, NeedsAdditionalInformation=True),
        common_columns + [
            ("SubmittedDateTime", "Submitted Date and Time"),
            ("AdditionalInformationRequestedDateTime", "Requested Date and Time"),
        ],
        "AdditionalInformationRequestedDateTime",
        query_prefix="information_",
    )
    ready_applications, ready_sort_columns = _sorted_applications(
        request,
        SubmittedApplications.objects.select_related("ActiveAssessment").filter(isReviewed=False, NeedsAdditionalInformation=False, ActiveAssessment__Status="completed"),
        common_columns + [("ActiveAssessment__CompletedAt", "Assessment Completed")],
        "ActiveAssessment__CompletedAt",
        query_prefix="ready_",
    )
    reviewed_applications, reviewed_sort_columns = _sorted_applications(
        request,
        SubmittedApplications.objects.filter(isReviewed=True),
        common_columns + [
            ("DecisionDateTime", "Decision Date and Time"),
            ("Decision", "Decision"),
        ],
        "DecisionDateTime",
        query_prefix="reviewed_",
    )
    return render(request, "admin/admin_landing.html", {
        "unreviewed_applications": unreviewed_applications,
        "started_applications": started_applications,
        "started_sort_columns": started_sort_columns,
        "started_sort_active": bool(request.GET.get("started_sort")),
        "information_applications": information_applications,
        "information_sort_columns": information_sort_columns,
        "information_sort_active": bool(request.GET.get("information_sort")),
        "reviewed_applications": reviewed_applications,
        "ready_applications": ready_applications,
        "ready_sort_columns": ready_sort_columns,
        "ready_sort_active": bool(request.GET.get("ready_sort")),
        "has_running_assessments": AIAssessment.objects.filter(
            Status__in=RUNNING, Application__ActiveAssessment_id=F("pk"), Application__isReviewed=False,
        ).exists(),
        "sort_columns": sort_columns,
        "reviewed_sort_columns": reviewed_sort_columns,
        "reviewed_sort_active": bool(request.GET.get("reviewed_sort")),
    })


@require_http_methods(["GET", "POST"])
def assessment_form(request):
    form = AssessmentForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            form.save()
        except DatabaseError:
            logger.exception("Error  assessment")
            messages.info(request, "Could not save. Check that the database is running, then try again.")
        else:
            messages.success(request, "Saved.")
            return redirect("user-portal")
    return render(request, "submission/submission_form.html", {"form": form})


@admin_login_required
@require_http_methods(["GET", "POST"])
def admin_settings(request):
    if request.method == "POST":
        if "add_policy" in request.POST:
            policy_name = (request.POST.get("policy_name") or "").strip()
            uploaded_file = request.FILES.get("policy_file")

            if not policy_name:
                messages.error(request, "Policy name is required.")
            elif not uploaded_file:
                messages.error(request, "A PDF file is required.")
            elif not uploaded_file.name.lower().endswith(".pdf"):
                messages.error(request, "Only PDF files are allowed.")
            elif len(policy_name) > 200:
                messages.error(request, "Policy name must be 200 characters or fewer.")
            else:
                document = EvalDocuments.objects.create(PolicyName=policy_name, DocumentFile=uploaded_file)
                try:
                    add_policy_to_vector_store(document)
                except Exception as exc:
                    messages.error(request, f"Policy saved locally. {exc}")
                else:
                    messages.success(request, "Policy added and ready for the agent.")
                return redirect("admin-settings")

        elif "delete_selected_documents" in request.POST:
            selected_ids = request.POST.getlist("selected_policy_ids")
            if selected_ids:
                documents = EvalDocuments.objects.filter(id__in=selected_ids)
                for document in documents:
                    name = document.PolicyName
                    try:
                        delete_policy(document)
                    except Exception as exc:
                        messages.error(request, f"{name}: {exc}")
                    else:
                        messages.success(request, f"{name}: deleted successfully.")
            else:
                messages.error(request, "Select at least one policy to delete.")
            return redirect("admin-settings")

    eval_documents = EvalDocuments.objects.all()
    return render(request, "admin/admin_settings.html", {"eval_documents": eval_documents})


@admin_login_required
@require_http_methods(["GET"])
def admin_application_detail(request, application_id):
    application = get_object_or_404(SubmittedApplications.objects.select_related("ActiveAssessment"), pk=application_id)
    return render(request, "admin/admin_application_detail.html", {
        "application": application,
        "information_form": AdditionalInformationRequestForm(),
        **_assessment_context(application),
    })


@admin_login_required
@require_http_methods(["POST"])
@transaction.atomic
def admin_request_information(request, application_id):
    application = get_object_or_404(
        SubmittedApplications.objects.select_for_update(),
        pk=application_id,
        isReviewed=False,
    )
    form = AdditionalInformationRequestForm(request.POST)
    if form.is_valid():
        invalidate_assessment(application)
        application.AdditionalInformationReason = form.cleaned_data["reason"]
        application.NeedsAdditionalInformation = True
        application.AdditionalInformationRequestedDateTime = timezone.now()
        application.save(update_fields=[
            "AdditionalInformationReason", "NeedsAdditionalInformation",
            "AdditionalInformationRequestedDateTime",
            "ActiveAssessment", "ReviewStarted",
        ])
        messages.success(request, "Additional information requested.")
        return redirect("admin_application_detail", application_id=application_id)
    return render(request, "admin/admin_application_detail.html", {
        "application": application,
        "information_form": form,
        "show_info_dialog": True,
    }, status=400)


@admin_login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def admin_review_app(request, application_id):
    application = get_object_or_404(
        SubmittedApplications.objects.select_for_update(),
        pk=application_id,
        isReviewed=False,
        NeedsAdditionalInformation=False,
    )
    context = _assessment_context(application)
    if not context["can_final_review"]:
        if request.method == "POST":
            messages.error(request, "The AI assessment must finish successfully before the final review can be saved.")
        return render(request, "admin/admin_review_app.html", {"application": application, **context}, status=409 if request.method == "POST" else 200)
    previous_review_details = (
        application.PolicyConflict,
        application.RelatedPolicy_id,
        application.SupportingInformation,
        application.Findings,
    )
    making_decision = request.method == "POST" and request.POST.get("action") == "decide"
    form_data = request.POST.copy() if request.method == "POST" else None
    if form_data is not None and not making_decision:
        form_data.pop("Decision", None)
        form_data.pop("Rationale", None)
    form = PolicyReviewForm(
        form_data,
        instance=application,
        require_decision=making_decision,
    )
    if request.method == "POST" and form.is_valid():
        review = form.save(commit=False)
        current_review_details = (
            review.PolicyConflict,
            review.RelatedPolicy_id,
            review.SupportingInformation,
            review.Findings,
        )
        update_fields = [
            "PolicyConflict", "RelatedPolicy",
            "SupportingInformation", "Findings",
        ]
        if making_decision:
            review.ReviewerName = AdminPortalAuth.objects.get(
                pk=request.session["admin_portal_id"],
            ).username
            review.DecisionDateTime = timezone.now()
            review.isReviewed = True
            update_fields.extend(["Decision", "Rationale", "ReviewerName", "DecisionDateTime", "isReviewed"])
            message = "Review completed."
            destination = f"{reverse('admin-landing')}?reviewed_sort=DecisionDateTime"
            should_save = True
        else:
            has_review_content = (
                review.PolicyConflict is True
                or review.RelatedPolicy_id is not None
                or bool((review.SupportingInformation or "").strip())
                or bool((review.Findings or "").strip())
            )
            details_changed = current_review_details != previous_review_details
            should_save = details_changed and (has_review_content or application.ReviewStarted)
            if should_save and not application.ReviewStarted:
                review.ReviewStarted = True
                update_fields.append("ReviewStarted")
            message = "Review draft saved." if should_save else "Review details unchanged."
            destination = "admin-landing"
        if should_save:
            review.save(update_fields=update_fields)
        messages.success(request, message)
        return redirect(destination)
    return render(request, "admin/admin_review_app.html", {
        "application": application,
        "form": form,
        "show_decision_dialog": making_decision,
        **context,
    })


@admin_login_required
@require_http_methods(["POST"])
@transaction.atomic
def admin_review_section(request, application_id):
    application = get_object_or_404(
        SubmittedApplications.objects.select_for_update(),
        pk=application_id,
        isReviewed=False,
        NeedsAdditionalInformation=False,
    )
    context = _assessment_context(application)
    if not context["can_final_review"] or request.POST.get("assessment_id") != str(application.ActiveAssessment_id):
        return JsonResponse({"error": "This assessment has changed or is not ready for review. Refresh the page."}, status=409)
    section_keys = [section["key"] for section in context["assessment_sections"] if section["key"] != "application"]
    section_key = request.POST.get("section")
    if section_key not in section_keys:
        return JsonResponse({"error": "Unknown assessment section."}, status=400)
    assessment = AIAssessment.objects.select_for_update().get(pk=application.ActiveAssessment_id)
    reviewed = set(assessment.ReviewedSections)
    reviewed.add(section_key)
    assessment.ReviewedSections = [key for key in section_keys if key in reviewed]
    assessment.save(update_fields=["ReviewedSections"])
    return JsonResponse({"reviewed_sections": assessment.ReviewedSections})


def _assessment_links(assessment):
    tools = assessment.ToolEvidence or {}
    titles = tools.get("url_titles", {})
    links = {}

    def add_link(url, title=""):
        if not url:
            return
        try:
            normalized = _url(url)
        except ValueError:
            return
        title = (titles.get(normalized) or title or "").strip()
        link = links.setdefault(normalized, {"url": url, "title": ""})
        if not link["title"] and title:
            link["title"] = title

    for source in assessment.Result.get("evidence", []):
        add_link(source.get("url"), source.get("title"))
    for url in tools.get("urls", []):
        add_link(url)
    for link in links.values():
        if not link["title"]:
            parts = urlsplit(link["url"])
            page = unquote(parts.path.rstrip("/").rsplit("/", 1)[-1]).replace("-", " ").replace("_", " ")
            link["title"] = f"{page} ({parts.hostname})" if page else parts.hostname
    return sorted(links.values(), key=lambda link: link["title"].casefold())


def _assessment_context(application):
    assessment = application.ActiveAssessment
    stale = bool(assessment and submission_snapshot(application) != assessment.InputSnapshot.get("submission"))
    ready = bool(assessment and assessment.Status == "completed" and not stale and assessment.Result)
    titles = {
        "application": "Application Identification", "risk_rating": "Overview",
        "policy_compliance": "Company Policy Compliance", **SECTION_TITLES,
        "evidence": "Evidence and Source Reliability", "risks": "Identified Security Risks",
        "mitigations": "Recommended Mitigations and Restrictions",
        "limitations": "Information Gaps and Assessment Limitations",
    }
    sections = []
    if ready:
        for key, title in titles.items():
            if key not in assessment.Result:
                continue
            value = assessment.Result[key]
            if key == "risk_rating":
                value = value.get("contributing_factors", [])
            sections.append({
                "key": key, "title": title, "value": value,
                "reviewed": key in assessment.ReviewedSections,
            })
    return {
        "assessment": assessment,
        "assessment_stale": stale,
        "can_recover_assessment": bool(assessment and assessment.can_recover and not stale),
        "can_final_review": ready,
        "assessment_sections": sections,
        "assessment_links": _assessment_links(assessment) if ready else [],
    }


@admin_login_required
@require_http_methods(["POST"])
def admin_start_review(request, application_id):
    application = get_object_or_404(SubmittedApplications, pk=application_id, isReviewed=False, NeedsAdditionalInformation=False)
    try:
        recovering = request.POST.get("recover") == "1"
        assessment, created = start_assessment(application.pk, retry=request.POST.get("retry") == "1", recover=recovering)
    except Exception:
        logger.exception("Could not start assessment for submission %s", application_id)
        messages.error(request, "Could not start the assessment. Check the database, vector store setting, and server logs.")
    else:
        if recovering:
            message = "AI assessment resumed." if created else "This assessment cannot be resumed or is already running."
        else:
            message = "AI assessment started." if created else "This submission already has an AI assessment."
        messages.success(request, message)
    return redirect("admin_review_app", application_id=application_id)


@admin_login_required
@require_http_methods(["GET"])
def admin_assessment_status(request, application_id):
    application = get_object_or_404(SubmittedApplications.objects.select_related("ActiveAssessment"), pk=application_id)
    assessment = application.ActiveAssessment
    return JsonResponse({
        "status": assessment.Status if assessment else "not_started",
        "label": assessment.get_Status_display() if assessment else "Not started",
        "elapsed_seconds": float(assessment.elapsed_seconds) if assessment else 0,
        "error": assessment.Error if assessment else "",
    })
