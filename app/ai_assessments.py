import json
import logging
import uuid
from datetime import datetime, timedelta, timezone as datetime_timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from openai import APIStatusError, OpenAI

from .assessment_schema import AssessmentResult, SECTION_TITLES
from .models import AIAssessment, EvalDocuments, SubmittedApplications

logger = logging.getLogger(__name__)
RUNNING = ("waiting", "submitting", "queued", "in_progress")
INSTRUCTION_PATH = Path(__file__).with_name("assessment_instructions.txt")
OUTPUT_DIRECTIONS = """
Use the supplied JSON schema to express all 15 required categories. Always search
the policy vector store first. Use web search for current vendor and vulnerability
evidence. Cite only files and URLs actually returned by those tools. Include their
exact file IDs or URLs in evidence. Reference evidence IDs from findings and risks.
Research the latest published stable downloadable version for the submitted
product and platform/channel using official download pages, release notes, or
published releases. Use Windows by default and prereleases only when explicitly
requested. Set application.version to the verified published version identifier
and include retrieved vendor evidence with the exact source URL and release date
if available. A null assessment_context.version or an unversioned download URL
does not mean the output version must be null. If the submitted link is pinned
to an older build, report the mismatch. Distinguish the researched download
version from a verified installed version; do not inspect or execute installers.
Only leave application.version null and report a version gap if official release
lookups cannot establish it. Use this researched version for vulnerability checks.
Locate, open, and review the vendor's actual privacy policy and customer DPA,
following official links and relevant incorporated documents. Discovery of a
link or a security-page summary is not a review. A requirement for the vendor's
suppliers to sign DPAs is not the customer's DPA. Unknown account details must
not prevent review of public terms; distinguish reviewed terms from unverified
account applicability or execution. Compare those terms with applicable retrieved
company policy requirements in policy_compliance, citing evidence IDs for both
the uploaded policy and vendor documents, and explain matches, conflicts, and
unresolved requirements. Summarize the reviewed terms in privacy and
retention_residency. Do not leave accessible documents unreviewed.
Use file_id and policy_id only for uploaded company policies actually retrieved
by file search, with exact IDs matching the supplied policy catalog. The catalog
alone is not retrieved evidence. Online sources MUST have null file_id and
policy_id. Policy versions must come from the documents, never from guesses.
If an applicable uploaded company policy cannot be retrieved, report not_verified,
identify it by name in the information gaps, and set unsupported file_id and
policy_id fields to null. If an online policy cannot be accessed after following
official links and searching the vendor's website, discard its
citation and findings, risks, and recommendations supported solely by it; remove
references to discarded evidence or risks and continue with supported findings.
Do not treat an inaccessible online policy as a missing uploaded company policy
or a security violation. Unknown data classification and deployment environment
must be reported as information gaps. No approved scoring
methodology is provided unless assessment_context.scoring_methodology is nonempty;
without it, risk_rating.score and scoring_methodology MUST be null. Every material
finding needs evidence IDs or an explicit unverified/assumption label. Return only
the assessment JSON. Do not make the administrator's final decision.
"""


def submission_snapshot(application):
    return {field: getattr(application, field) for field in (
        "ApplicationName", "SubmitterDepartment", "Website", "DownloadLink",
        "ApplicationPurpose", "BusinessJustification", "Notes",
    )}


@transaction.atomic
def start_assessment(application_id, retry=False, recover=False):
    application = SubmittedApplications.objects.select_for_update().get(
        pk=application_id, isReviewed=False, NeedsAdditionalInformation=False,
    )
    if application.ActiveAssessment_id:
        previous = application.ActiveAssessment
        stale = submission_snapshot(application) != previous.InputSnapshot.get("submission")
        if recover:
            if previous.can_recover and not stale:
                # Retrieve the stored response first, including its original tool sources.
                previous.Status = "queued"
                previous.CompletedAt = previous.ElapsedSeconds = None
                previous.Error = ""
                previous.NextPollAt = timezone.now()
                previous.save(update_fields=["Status", "CompletedAt", "ElapsedSeconds", "Error", "NextPollAt"])
                return previous, True
            return previous, False
        if not (retry and (previous.can_retry or stale)):
            return previous, False
    if recover:
        raise ValueError("There is no assessment to resume.")
    store_id = settings.OPENAI_POLICY_VECTOR_STORE_ID.strip()
    if not store_id:
        raise Exception("Configure OPENAI_POLICY_VECTOR_STORE_ID before starting a review.")
    instructions = INSTRUCTION_PATH.read_text(encoding="utf-8-sig") + "\n" + OUTPUT_DIRECTIONS
    catalog = [
        {"policy_id": doc.pk, "file_id": doc.OpenAIFileID, "name": doc.PolicyName}
        for doc in EvalDocuments.objects.filter(VectorStoreStatus="ready").exclude(OpenAIFileID="")
    ]
    assessment = AIAssessment.objects.create(
        Application=application,
        Model=settings.OPENAI_ASSESSMENT_MODEL,
        Instructions=instructions,
        VectorStoreID=store_id,
        PolicySnapshot=catalog,
        InputSnapshot={
            "submission": submission_snapshot(application),
            "assessment_context": {
                "version": None, "data_classification": None,
                "deployment_environment": "Managed Windows endpoints; further details not supplied",
                "scoring_methodology": settings.ASSESSMENT_SCORING_METHODOLOGY,
            },
        },
        NextPollAt=timezone.now(),
    )
    application.ActiveAssessment = assessment
    application.ReviewStarted = True
    application.save(update_fields=["ActiveAssessment", "ReviewStarted"])
    return assessment, True


def invalidate_assessment(application):
    """Call within the transaction that requests or saves updated submission data."""
    if application.ActiveAssessment_id:
        assessment = application.ActiveAssessment
        _finish(assessment, "superseded", "Submission information changed.")
    application.ActiveAssessment = None
    application.ReviewStarted = False


def _finish(assessment, status, error="", completed_at=None, **extra):
    now = timezone.now()
    if completed_at is not None:
        now = max(assessment.StartedAt, min(now, completed_at))
    elapsed = Decimal(str(max(0, (now - assessment.StartedAt).total_seconds()))).quantize(Decimal("0.001"))
    fields = dict(Status=status, Error=error[:4000], CompletedAt=now, ElapsedSeconds=elapsed, CorrectionPending=False, **extra)
    query = AIAssessment.objects.filter(pk=assessment.pk)
    if assessment.LeaseToken:
        query = query.filter(LeaseToken=assessment.LeaseToken)
    # Superseded assessments must never become ready after a concurrent completion.
    if status != "superseded":
        query = query.exclude(Status="superseded")
    query.update(**fields)


def _url(value):
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Evidence contains an invalid URL.")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), parts.query, ""))


def _tool_evidence(payload):
    files, urls = set(), set()
    url_titles = {}
    searched_policies = False
    for item in payload.get("output", []):
        if item.get("type") == "file_search_call":
            searched_policies |= item.get("status") == "completed"
            files.update(result["file_id"] for result in item.get("results") or [] if result.get("file_id"))
        if item.get("type") == "web_search_call":
            action = item.get("action") or {}
            for source in action.get("sources") or []:
                if source.get("url"):
                    url = _url(source["url"])
                    urls.add(url)
                    if source.get("title"):
                        url_titles[url] = source["title"]
            if item.get("status") == "completed" and action.get("type") in ("open_page", "find_in_page") and action.get("url"):
                urls.add(_url(action["url"]))
        for content in item.get("content") or []:
            for annotation in content.get("annotations") or []:
                if annotation.get("type") == "file_citation" and annotation.get("file_id"):
                    files.add(annotation["file_id"])
                if annotation.get("type") == "url_citation" and annotation.get("url"):
                    url = _url(annotation["url"])
                    urls.add(url)
                    if annotation.get("title"):
                        url_titles[url] = annotation["title"]
    return {"file_ids": sorted(files), "urls": sorted(urls), "url_titles": url_titles, "searched_policies": searched_policies}


def _merge_tool_evidence(previous, current):
    return {
        "file_ids": sorted(set(previous.get("file_ids", [])) | set(current["file_ids"])),
        "urls": sorted(set(previous.get("urls", [])) | set(current["urls"])),
        "url_titles": {**previous.get("url_titles", {}), **current.get("url_titles", {})},
        "searched_policies": bool(previous.get("searched_policies") or current["searched_policies"]),
    }


def validate_assessment(assessment, payload):
    content = [part for item in payload.get("output", []) for part in item.get("content") or []]
    if any(part.get("type") == "refusal" for part in content):
        raise ValueError("OpenAI refused the assessment.")
    text = "".join(part.get("text", "") for part in content if part.get("type") == "output_text")
    result = AssessmentResult.model_validate_json(text)
    tools = _merge_tool_evidence(assessment.ToolEvidence, _tool_evidence(payload))
    if not tools["searched_policies"]:
        raise ValueError("The assessment did not search the policy vector store.")
    if not tools["file_ids"] and not any(finding.status == "not_verified" for finding in result.policy_compliance):
        raise ValueError("Unavailable policy evidence must be reported as not verified.")
    if not assessment.InputSnapshot["assessment_context"]["scoring_methodology"] and (
        result.risk_rating.score is not None or result.risk_rating.scoring_methodology is not None
    ):
        raise ValueError("A numerical risk score requires an approved scoring methodology.")
    catalog = {entry["policy_id"]: entry["file_id"] for entry in assessment.PolicySnapshot}
    evidence = {source.id: source for source in result.evidence}
    if len(evidence) != len(result.evidence):
        raise ValueError("Evidence IDs must be unique.")
    for source in result.evidence:
        if source.file_id and source.file_id not in tools["file_ids"]:
            raise ValueError("A cited policy file was not returned by file search.")
        if source.url and _url(source.url) not in tools["urls"]:
            raise ValueError(f"A cited URL was not returned by web search: evidence {source.id}, URL {source.url}.")
        if source.policy_id is not None and (
            source.policy_id not in catalog or catalog[source.policy_id] != source.file_id
        ):
            raise ValueError("A policy reference does not match the supplied policy catalog.")
        if not (source.file_id or source.url) and source.verification not in ("unverified", "assumption"):
            raise ValueError("Verified evidence requires a retrieved source.")

    def check_refs(refs):
        if any(ref not in evidence for ref in refs):
            raise ValueError("A finding references an unknown evidence ID.")

    for name in SECTION_TITLES:
        for finding in getattr(result, name).findings:
            check_refs(finding.evidence_ids)
            if not finding.evidence_ids and finding.verification not in ("unverified", "assumption"):
                raise ValueError("A verified finding requires supporting evidence.")
    for finding in result.policy_compliance:
        check_refs(finding.evidence_ids)
        if finding.policy_id is not None and (
            finding.policy_id not in catalog or catalog[finding.policy_id] != finding.file_id
        ):
            raise ValueError("A policy finding does not match the supplied policy catalog.")
        if finding.status != "not_verified" and (
            finding.file_id not in tools["file_ids"]
            or not any(evidence[ref].file_id == finding.file_id for ref in finding.evidence_ids)
        ):
            raise ValueError("A policy conclusion requires retrieved policy evidence.")
    risk_ids = {risk.id for risk in result.risks}
    if len(risk_ids) != len(result.risks):
        raise ValueError("Risk IDs must be unique.")
    for risk in result.risks:
        check_refs(risk.evidence_ids)
        if risk.confirmation == "confirmed" and not risk.evidence_ids:
            raise ValueError("A confirmed risk requires supporting evidence.")
        if any(policy_id not in catalog for policy_id in risk.policy_ids):
            raise ValueError("A risk references an unknown policy.")
    if any(ref not in risk_ids for mitigation in result.mitigations for ref in mitigation.risk_ids):
        raise ValueError("A mitigation references an unknown risk.")
    return result.model_dump(mode="json"), tools


def _consume_response(assessment, response):
    payload = response.model_dump(mode="json")
    status = payload["status"]
    if status in ("queued", "in_progress"):
        AIAssessment.objects.filter(pk=assessment.pk, LeaseToken=assessment.LeaseToken).exclude(Status="superseded").update(
            Status=status, Error="", NextPollAt=timezone.now() + timedelta(seconds=settings.ASSESSMENT_POLL_SECONDS),
        )
    elif status == "completed":
        if any(part.get("type") == "refusal" for item in payload.get("output", []) for part in item.get("content") or []):
            _finish(assessment, "refused", "OpenAI declined to return an assessment.")
            return
        try:
            result, tools = validate_assessment(assessment, payload)
        except ValueError as exc:
            tools = _merge_tool_evidence(assessment.ToolEvidence, _tool_evidence(payload))
            if assessment.CorrectionAttempts < AIAssessment.MAX_CORRECTION_ATTEMPTS:
                AIAssessment.objects.filter(pk=assessment.pk, LeaseToken=assessment.LeaseToken, Status__in=RUNNING).update(
                    Status="waiting", CorrectionPending=True, CorrectionAttempts=F("CorrectionAttempts") + 1,
                    ToolEvidence=tools, Error=str(exc)[:4000], NextPollAt=timezone.now(),
                )
            else:
                _finish(assessment, "invalid", str(exc), ToolEvidence=tools)
            return
        completed_at = payload.get("completed_at")
        completed_at = datetime.fromtimestamp(completed_at, datetime_timezone.utc) if completed_at else None
        _finish(assessment, "completed", completed_at=completed_at, Result=result, ToolEvidence=tools)
    else:
        error = payload.get("error") or payload.get("incomplete_details") or {}
        message = error.get("message") or error.get("reason") or f"OpenAI ended the assessment with status {status}."
        _finish(assessment, status if status in ("failed", "cancelled", "incomplete") else "failed", message)


def process_assessment(assessment_id):
    """Claim one job without holding a database transaction during API calls."""
    now = timezone.now()
    token = uuid.uuid4().hex
    available = Q(LeaseUntil__isnull=True) | Q(LeaseUntil__lt=now)
    claimed = AIAssessment.objects.filter(pk=assessment_id, Status__in=RUNNING).filter(available).update(
        LeaseToken=token, LeaseUntil=now + timedelta(minutes=5),
    )
    if not claimed:
        return
    assessment = AIAssessment.objects.select_related("Application").get(pk=assessment_id)
    sending = False
    try:
        if assessment.Status not in RUNNING:
            return
        application = assessment.Application
        if application.ActiveAssessment_id != assessment.pk or application.isReviewed or application.NeedsAdditionalInformation:
            _finish(assessment, "superseded", "The submission is no longer awaiting this assessment.")
            return
        if submission_snapshot(application) != assessment.InputSnapshot["submission"]:
            _finish(assessment, "failed", "Submission details changed. Start a new assessment.")
            return
        if assessment.Status == "submitting" and (not assessment.ResponseID or assessment.CorrectionPending):
            _finish(assessment, "failed", "Sending was interrupted before a response ID was saved. Check OpenAI before retrying; a request may already exist.")
            return
        if not settings.OPENAI_API_KEY:
            raise Exception("OPENAI_API_KEY is not configured for the assessment worker.")
        with OpenAI(api_key=settings.OPENAI_API_KEY, timeout=60.0, max_retries=0) as client:
            if assessment.ResponseID and not assessment.CorrectionPending:
                response = client.responses.retrieve(
                    assessment.ResponseID,
                    include=["file_search_call.results", "web_search_call.action.sources"],
                )
            else:
                dispatch_fields = {"Status": "submitting"}
                if assessment.SentAt is None:
                    dispatch_fields["SentAt"] = now
                if not AIAssessment.objects.filter(pk=assessment.pk, LeaseToken=token, Status="waiting").update(**dispatch_fields):
                    return
                assessment.Status = "submitting"
                sending = True
                continuation = {}
                request_input = json.dumps({**assessment.InputSnapshot, "policy_catalog": assessment.PolicySnapshot})
                if assessment.CorrectionPending:
                    continuation["previous_response_id"] = assessment.ResponseID
                    request_input = json.dumps({
                        "task": "Correct the previous assessment and return the complete assessment JSON using the same schema.",
                        "validation_error": assessment.Error,
                        "retrieved_sources": assessment.ToolEvidence,
                        "correction_rules": (
                            "Use only sources actually retrieved in this response chain. Use file_id and policy_id only "
                            "for uploaded company policies returned by file search with IDs matching the policy catalog; "
                            "catalog entries alone are not retrieved evidence. For an unretrieved uploaded policy, "
                            "search for it before citing it; if still unavailable, set its file_id and policy_id to null "
                            "in evidence and policy findings, mark its compliance finding not_verified and unsupported "
                            "evidence unverified, and identify the missing uploaded policy by name in information gaps. "
                            "Online sources must have null file_id and policy_id. For an unretrieved URL, search or open "
                            "it before citing it. If an online policy remains inaccessible, discard its evidence and "
                            "findings, risks, and recommendations supported solely by it, and continue; do not report it "
                            "as a missing uploaded policy or a security violation. For other unsupported sources, remove "
                            "the URL, mark remaining unsupported evidence and claims unverified or suspected, and record "
                            "the information gap. Remove dangling references to discarded evidence and risks. "
                            "Do not invent replacement citations. "
                            "Preserve supported findings and policy evidence. Correct all validation problems."
                        ),
                    })
                response = client.responses.create(
                    model=assessment.Model, background=True, store=True,
                    instructions=assessment.Instructions,
                    input=request_input,
                    tools=[{"type": "file_search", "vector_store_ids": [assessment.VectorStoreID]}, {"type": "web_search"}],
                    tool_choice="auto" if assessment.CorrectionPending else "required",
                    include=["file_search_call.results", "web_search_call.action.sources"],
                    reasoning={"effort": "medium"},
                    max_output_tokens=16000,
                    text={"format": {"type": "json_schema", "name": "application_security_assessment", "strict": True, "schema": AssessmentResult.model_json_schema()}},
                    metadata={"assessment_id": str(assessment.pk), "submission_id": str(application.pk)},
                    **continuation,
                )
                # Persist before validation; a later polling request always uses this ID.
                assessment.ResponseID = response.id
                AIAssessment.objects.filter(pk=assessment.pk, LeaseToken=token).update(ResponseID=response.id, CorrectionPending=False)
                assessment.CorrectionPending = False
                sending = False
            _consume_response(assessment, response)
    except Exception as exc:
        logger.exception("Assessment %s could not be processed", assessment.pk)
        if assessment.ResponseID and not assessment.CorrectionPending and not sending and not (
            isinstance(exc, APIStatusError) and exc.status_code in (400, 401, 403, 404)
        ):
            # A temporary retrieve failure must not submit a second paid assessment.
            AIAssessment.objects.filter(pk=assessment.pk, LeaseToken=token, Status__in=RUNNING).update(
                Error="Could not check OpenAI. Polling will resume using the same response ID.",
                NextPollAt=timezone.now() + timedelta(seconds=15),
            )
        else:
            _finish(assessment, "failed", f"OpenAI assessment request failed: {type(exc).__name__}. Check worker logs and OpenAI before retrying.")
    finally:
        AIAssessment.objects.filter(pk=assessment.pk, LeaseToken=token).update(LeaseToken="", LeaseUntil=None)


def poll_assessments():
    now = timezone.now()
    due = AIAssessment.objects.filter(Status__in=RUNNING).filter(
        Q(NextPollAt__isnull=True) | Q(NextPollAt__lte=now),
    ).order_by("StartedAt").values_list("pk", flat=True)
    for assessment_id in list(due):
        process_assessment(assessment_id)
