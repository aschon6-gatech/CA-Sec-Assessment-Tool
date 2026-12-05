import json
import os
import runpy
from copy import deepcopy
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.hashers import make_password
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from httpx2 import Client as HTTPClient, MockTransport, Request
from httpx2 import Response as HTTPResponse
from openai import APIConnectionError, OpenAI as RealOpenAI

from .ai_assessments import _merge_tool_evidence, _tool_evidence, process_assessment, start_assessment, submission_snapshot, validate_assessment
from .assessment_schema import AssessmentResult, SECTION_TITLES
from .models import AIAssessment, AdminPortalAuth, EvalDocuments, SubmittedApplications


def result_fixture():
    return {
        "schema_version": "1",
        "application": {"name": "Example App", "vendor": None, "version": None, "website": None,
                        "supported_operating_systems": ["Windows"], "functionality": "Document editing"},
        "risk_rating": {"score": None, "confidence": "low", "scoring_methodology": None,
                        "contributing_factors": ["Insufficient evidence"], "explanation": "No scoring methodology supplied."},
        "policy_compliance": [{"policy_id": None, "file_id": None, "policy_name": "Applicable company policies",
                               "policy_version": None, "section": None, "requirement": "Not established",
                               "status": "not_verified", "details": "No applicable policy passages were retrieved.", "evidence_ids": []}],
        **{key: {"summary": f"Assessment of {title}", "findings": []} for key, title in SECTION_TITLES.items()},
        "evidence": [], "risks": [], "mitigations": [],
        "limitations": {"information_gaps": ["Application version and data classification were not supplied."],
                        "assumptions": [], "conflicting_evidence": [], "technical_limitations": ["No dynamic testing performed."],
                        "required_follow_up": ["Confirm the application version."]},
    }


def completed_payload(result=None):
    return {"id": "resp-test", "status": "completed", "completed_at": int(timezone.now().timestamp()),
            "output": [
                {"type": "file_search_call", "id": "fs-test", "status": "completed", "queries": ["app policy"], "results": []},
                {"type": "message", "id": "msg-test", "status": "completed", "role": "assistant",
                 "content": [{"type": "output_text", "text": json.dumps(result or result_fixture()), "annotations": []}]},
            ]}


def response(payload):
    return SimpleNamespace(id=payload["id"], model_dump=lambda **kwargs: deepcopy(payload))


def citation_payload(url="https://invented.example", response_id="resp-test", include_sources=True):
    result = result_fixture()
    result["evidence"] = [{
        "id": "web-1", "title": "Vendor security", "source_type": "vendor", "url": url,
        "file_id": None, "policy_id": None, "policy_version": None, "section": None,
        "publication_date": None, "verification": "vendor_claim", "details": "Vendor security information",
    }]
    payload = completed_payload(result)
    payload["id"] = response_id
    if include_sources:
        payload["output"].insert(0, {
            "type": "web_search_call", "status": "completed",
            "action": {"type": "search", "sources": [{"url": "https://vendor.example/security"}]},
        })
    else:
        # A correction may only return a message and reuse earlier tool evidence.
        payload["output"] = payload["output"][-1:]
    return payload


@override_settings(OPENAI_API_KEY="test-key", OPENAI_POLICY_VECTOR_STORE_ID="vs-test", ASSESSMENT_SCORING_METHODOLOGY="")
class AIAssessmentTests(TestCase):
    def setUp(self):
        AIAssessment.objects.all().delete()
        SubmittedApplications.objects.all().delete()
        EvalDocuments.objects.all().delete()
        self.application = SubmittedApplications.objects.create(
            SubmitterName="Taylor", SubmitterDepartment="IT Support", ApplicationName="Example App",
            ApplicationPurpose="Document editing", BusinessJustification="Needed for work",
        )
        admin = AdminPortalAuth.objects.create(username="ai-reviewer", password=make_password("test"))
        session = self.client.session
        session["admin_portal_id"] = admin.pk
        session["admin_portal_hash"] = admin.get_session_auth_hash()
        session.save()
        self.start_url = reverse("admin-start-review", args=[self.application.pk])
        self.review_url = reverse("admin_review_app", args=[self.application.pk])
        sdk = patch("app.ai_assessments.OpenAI")
        self.sdk = sdk.start()
        self.addCleanup(sdk.stop)
        self.remote = self.sdk.return_value.__enter__.return_value
        self.remote.responses.create.return_value = response({"id": "resp-test", "status": "queued", "output": []})
        self.remote.responses.retrieve.return_value = response(completed_payload())
        logger = patch("app.ai_assessments.logger")
        logger.start()
        self.addCleanup(logger.stop)

    def start(self):
        assessment, created = start_assessment(self.application.pk)
        self.application.refresh_from_db()
        return assessment

    def complete(self, result=None):
        assessment = self.start()
        self.remote.responses.create.return_value = response(completed_payload(result))
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        return assessment

    def test_start_is_post_authenticated_and_idempotent(self):
        self.assertEqual(self.client.get(self.start_url).status_code, 405)
        response_page = self.client.post(self.start_url, follow=True)
        self.assertContains(response_page, "AI assessment started.")
        self.application.refresh_from_db()
        assessment = self.application.ActiveAssessment
        self.assertEqual(assessment.Status, "waiting")
        self.assertTrue(self.application.ReviewStarted)
        self.assertEqual(assessment.InputSnapshot["submission"], submission_snapshot(self.application))
        self.assertIn("Never fabricate evidence", assessment.Instructions)
        self.client.post(self.start_url)
        self.assertEqual(AIAssessment.objects.count(), 1)
        self.sdk.assert_not_called()
        self.client.cookies.clear()
        self.assertEqual(self.client.post(self.start_url).status_code, 302)
        self.assertEqual(self.client.get(reverse("admin-assessment-status", args=[self.application.pk])).status_code, 302)

    def test_worker_dispatches_once_then_polls_and_saves_elapsed_result(self):
        assessment = self.start()
        AIAssessment.objects.filter(pk=assessment.pk).update(StartedAt=timezone.now() - timedelta(seconds=20))
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.ResponseID, "resp-test")
        self.assertEqual(assessment.Status, "queued")
        self.assertIsNotNone(assessment.SentAt)
        self.assertIsNone(assessment.CompletedAt)
        request = self.remote.responses.create.call_args.kwargs
        self.assertTrue(request["background"])
        self.assertTrue(request["store"])
        self.assertEqual(request["model"], "gpt-6.1-terra")
        self.assertEqual(request["tools"][0]["vector_store_ids"], ["vs-test"])
        self.assertEqual(request["tools"][1]["type"], "web_search")
        self.assertTrue(request["text"]["format"]["strict"])
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "completed")
        self.assertIsNotNone(assessment.CompletedAt)
        self.assertGreater(assessment.ElapsedSeconds, 18)
        self.assertEqual(assessment.Result, result_fixture())
        self.remote.responses.create.assert_called_once()
        self.remote.responses.retrieve.assert_called_once_with(
            "resp-test", include=["file_search_call.results", "web_search_call.action.sources"],
        )
        self.application.refresh_from_db()
        self.assertFalse(self.application.isReviewed)
        self.assertFalse(self.application.Decision)

    def test_ready_section_results_warnings_and_human_decision(self):
        result = result_fixture()
        result["risks"] = [{"id": "risk-1", "title": "Possible external data transfer", "details": "Requires investigation.",
                            "severity": "high", "likelihood": "unknown", "business_impact": "Potential data exposure",
                            "confirmation": "suspected", "evidence_ids": [], "policy_ids": []}]
        assessment = self.complete(result)
        landing = self.client.get(reverse("admin-landing"))
        self.assertQuerySetEqual(landing.context["ready_applications"], [self.application])
        self.assertQuerySetEqual(landing.context["started_applications"], [])
        self.assertLess(landing.content.index(b">Ready for Final Review<"), landing.content.index(b">Reviewed<"))
        page = self.client.get(self.review_url)
        self.assertContains(page, "Possible external data transfer")
        self.assertContains(page, 'aria-label="Warning"')
        self.assertContains(page, "Final Decision")
        for title in SECTION_TITLES.values():
            self.assertContains(page, title)
        self.assertContains(self.client.get(reverse("user-portal")), "Ready for Final Review")
        page = self.client.post(self.review_url, {"action": "decide", "PolicyConflict": "False",
                                                "Decision": "Rejected", "Rationale": "Unacceptable exposure.",
                                                "Findings": "Possible external data transfer."}, follow=True)
        self.application.refresh_from_db()
        self.assertTrue(self.application.isReviewed)
        self.assertEqual(self.application.ReviewerName, "ai-reviewer")
        self.assertQuerySetEqual(page.context["ready_applications"], [])
        assessment.refresh_from_db()
        self.assertEqual(assessment.Result, result)
        self.assertContains(self.client.get(reverse("admin_application_detail", args=[self.application.pk])), "Possible external data transfer")

    def test_no_final_decision_before_successful_assessment(self):
        for started in (False, True):
            if started:
                self.start()
            page = self.client.post(self.review_url, {"action": "decide", "Decision": "Approved", "PolicyConflict": "False"})
            self.assertEqual(page.status_code, 409)
            self.assertNotContains(page, 'id="make-decision"', status_code=409)
        self.application.refresh_from_db()
        self.assertFalse(self.application.isReviewed)

    def test_terminal_failures_refusals_and_invalid_json_are_not_ready(self):
        payloads = [
            {"id": "resp-test", "status": state, "output": [], "incomplete_details": {"reason": "max_output_tokens"}}
            for state in ("failed", "incomplete", "cancelled")
        ] + [
            {"id": "resp-test", "status": "completed", "output": [{"content": [{"type": "refusal", "refusal": "Declined"}]}]},
            {"id": "resp-test", "status": "completed", "output": [{"content": [{"type": "output_text", "text": "not json"}]}]},
        ]
        for payload, expected in zip(payloads, ("failed", "incomplete", "cancelled", "refused", "invalid")):
            with self.subTest(status=expected):
                if self.application.ActiveAssessment_id:
                    assessment, _ = start_assessment(self.application.pk, retry=True)
                else:
                    assessment = self.start()
                if expected == "invalid":
                    AIAssessment.objects.filter(pk=assessment.pk).update(CorrectionAttempts=AIAssessment.MAX_CORRECTION_ATTEMPTS)
                self.remote.responses.create.return_value = response(payload)
                process_assessment(assessment.pk)
                assessment.refresh_from_db()
                self.assertEqual(assessment.Status, expected)
                self.assertIsNotNone(assessment.ElapsedSeconds)
                self.assertIsNone(assessment.Result)
                self.assertFalse(self.client.get(reverse("admin-landing")).context["ready_applications"].exists())
                self.application.refresh_from_db()

    def test_transient_poll_failure_keeps_response_id_and_never_resubmits(self):
        assessment = self.start()
        process_assessment(assessment.pk)
        self.remote.responses.retrieve.side_effect = APIConnectionError(request=Request("GET", "https://api.openai.com"))
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "queued")
        self.assertIn("same response ID", assessment.Error)
        self.assertEqual(assessment.LeaseToken, "")
        self.remote.responses.retrieve.side_effect = None
        process_assessment(assessment.pk)
        self.remote.responses.create.assert_called_once()
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "completed")

    def test_invalid_citation_is_corrected_using_prior_research_and_polled(self):
        assessment = self.start()
        self.remote.responses.create.return_value = response(citation_payload())
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "waiting")
        self.assertTrue(assessment.CorrectionPending)
        self.assertEqual(assessment.CorrectionAttempts, 1)
        self.assertIsNone(assessment.CompletedAt)
        self.assertIn("https://invented.example", assessment.Error)
        self.assertEqual(assessment.ToolEvidence["urls"], ["https://vendor.example/security"])
        sent_at = assessment.SentAt
        self.assertNotContains(self.client.get(self.review_url), 'id="make-decision"')
        self.remote.responses.create.return_value = response({"id": "resp-correction", "status": "queued", "output": []})
        process_assessment(assessment.pk)
        request = self.remote.responses.create.call_args.kwargs
        self.assertEqual(request["previous_response_id"], "resp-test")
        self.assertEqual(request["instructions"], assessment.Instructions)
        self.assertEqual(request["tool_choice"], "auto")
        self.assertIn("https://invented.example", json.loads(request["input"])["validation_error"])
        self.remote.responses.retrieve.return_value = response(citation_payload(
            "https://vendor.example/security", "resp-correction", include_sources=False,
        ))
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "completed")
        self.assertFalse(assessment.CorrectionPending)
        self.assertEqual(assessment.ResponseID, "resp-correction")
        self.assertIsNotNone(assessment.ElapsedSeconds)
        self.assertEqual(assessment.SentAt, sent_at)
        self.remote.responses.retrieve.assert_called_once_with(
            "resp-correction", include=["file_search_call.results", "web_search_call.action.sources"],
        )
        self.assertEqual(self.remote.responses.create.call_count, 2)
        self.assertTrue(self.client.get(self.review_url).context["can_final_review"])

    def test_corrections_stop_after_two_attempts_and_do_not_accept_invented_urls(self):
        assessment = self.start()
        self.remote.responses.create.return_value = response(citation_payload())
        for attempt in range(3):
            process_assessment(assessment.pk)
            assessment.refresh_from_db()
            self.assertIsNone(assessment.Result)
        self.assertEqual(assessment.Status, "invalid")
        self.assertEqual(assessment.CorrectionAttempts, 2)
        self.assertFalse(assessment.can_recover)
        self.assertFalse(assessment.CorrectionPending)
        self.assertEqual(self.remote.responses.create.call_count, 3)
        process_assessment(assessment.pk)
        self.assertEqual(self.remote.responses.create.call_count, 3)
        self.assertNotContains(self.client.get(self.review_url), "Resume AI Assessment")

    def test_existing_invalid_assessment_can_resume_without_restarting(self):
        assessment = self.start()
        AIAssessment.objects.filter(pk=assessment.pk).update(
            Status="invalid", ResponseID="resp-original", Error="A cited URL was not returned by web search.",
            CompletedAt=timezone.now(), ElapsedSeconds=12,
        )
        self.assertContains(self.client.get(self.review_url), "Resume AI Assessment")
        page = self.client.post(self.start_url, {"recover": "1"}, follow=True)
        self.assertContains(page, "AI assessment resumed.")
        self.client.post(self.start_url, {"recover": "1"})
        self.assertEqual(AIAssessment.objects.count(), 1)
        self.sdk.assert_not_called()
        self.remote.responses.retrieve.return_value = response(citation_payload(response_id="resp-original"))
        process_assessment(assessment.pk)
        self.remote.responses.retrieve.assert_called_once_with(
            "resp-original", include=["file_search_call.results", "web_search_call.action.sources"],
        )
        self.remote.responses.create.assert_not_called()
        assessment.refresh_from_db()
        self.assertTrue(assessment.CorrectionPending)
        self.assertIsNone(assessment.ElapsedSeconds)
        self.assertEqual(assessment.CorrectionAttempts, 1)

    def test_resume_cannot_reuse_research_after_submission_changes(self):
        assessment = self.start()
        AIAssessment.objects.filter(pk=assessment.pk).update(Status="invalid", ResponseID="resp-original")
        self.application.Notes = "Changed submission"
        self.application.save(update_fields=["Notes"])
        self.assertNotContains(self.client.get(self.review_url), "Resume AI Assessment")
        self.client.post(self.start_url, {"recover": "1"})
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "invalid")
        self.sdk.assert_not_called()

    def test_interrupted_or_uncertain_correction_send_does_not_resubmit(self):
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted):
                assessment = self.start() if not interrupted else start_assessment(self.application.pk, retry=True)[0]
                self.remote.responses.create.return_value = response(citation_payload())
                process_assessment(assessment.pk)
                if interrupted:
                    AIAssessment.objects.filter(pk=assessment.pk).update(Status="submitting")
                else:
                    self.remote.responses.create.side_effect = APIConnectionError(request=Request("POST", "https://api.openai.com"))
                calls = self.remote.responses.create.call_count
                process_assessment(assessment.pk)
                process_assessment(assessment.pk)
                assessment.refresh_from_db()
                self.assertEqual(assessment.Status, "failed")
                self.assertEqual(self.remote.responses.create.call_count, calls + (0 if interrupted else 1))
                self.remote.responses.create.side_effect = None

    def test_correction_poll_errors_reuse_new_id_and_submission_changes_cancel_correction(self):
        assessment = self.start()
        self.remote.responses.create.return_value = response(citation_payload())
        process_assessment(assessment.pk)
        self.remote.responses.create.return_value = response({"id": "resp-correction", "status": "queued", "output": []})
        process_assessment(assessment.pk)
        self.remote.responses.retrieve.side_effect = APIConnectionError(request=Request("GET", "https://api.openai.com"))
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.ResponseID, "resp-correction")
        self.assertEqual(assessment.Status, "queued")
        self.assertEqual(self.remote.responses.create.call_count, 2)
        self.client.post(reverse("admin-request-information", args=[self.application.pk]), {"reason": "Confirm version."})
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "superseded")
        self.assertEqual(self.remote.responses.create.call_count, 2)

    def test_opened_web_pages_are_valid_sources_and_policy_evidence_survives_correction(self):
        policy = EvalDocuments.objects.create(PolicyName="Policy", DocumentFile="policy.pdf", OpenAIFileID="file-policy", VectorStoreStatus="ready")
        assessment = self.start()
        payload = citation_payload("https://opened.example/security")
        payload["output"][0]["action"] = {"type": "open_page", "url": "https://opened.example/security"}
        _, tools = validate_assessment(assessment, payload)
        self.assertIn("https://opened.example/security", tools["urls"])
        payload["output"][0]["status"] = "failed"
        with self.assertRaisesRegex(ValueError, "URL was not returned"):
            validate_assessment(assessment, payload)
        # The correction need not repeat a file search that already retrieved this policy.
        assessment.ToolEvidence = {"file_ids": ["file-policy"], "urls": [], "searched_policies": True}
        result = result_fixture()
        result["evidence"] = [{"id": "p1", "title": "Policy", "source_type": "policy", "url": None,
                               "file_id": "file-policy", "policy_id": policy.pk, "policy_version": "1", "section": "2",
                               "publication_date": None, "verification": "verified", "details": "Actual policy requirement"}]
        result["policy_compliance"][0].update(policy_id=policy.pk, file_id="file-policy", status="compliant", evidence_ids=["p1"])
        payload = completed_payload(result)
        payload["output"] = payload["output"][-1:]
        validated, _ = validate_assessment(assessment, payload)
        self.assertEqual(validated["policy_compliance"][0]["status"], "compliant")

    def test_interrupted_dispatch_is_not_automatically_resubmitted(self):
        assessment = self.start()
        AIAssessment.objects.filter(pk=assessment.pk).update(Status="submitting", LeaseUntil=timezone.now() - timedelta(seconds=1))
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "failed")
        self.assertIn("interrupted", assessment.Error)
        self.sdk.assert_not_called()

    def test_another_worker_cannot_claim_a_leased_assessment(self):
        assessment = self.start()
        AIAssessment.objects.filter(pk=assessment.pk).update(LeaseToken="other-worker", LeaseUntil=timezone.now() + timedelta(minutes=1))
        process_assessment(assessment.pk)
        self.sdk.assert_not_called()

    def test_missing_key_and_send_failure_are_recorded_without_automatic_resubmission(self):
        assessment = self.start()
        with override_settings(OPENAI_API_KEY=""):
            process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "failed")
        self.sdk.assert_not_called()
        new, _ = start_assessment(self.application.pk, retry=True)
        self.remote.responses.create.side_effect = APIConnectionError(request=Request("POST", "https://api.openai.com"))
        process_assessment(new.pk)
        process_assessment(new.pk)
        new.refresh_from_db()
        self.assertEqual(new.Status, "failed")
        self.remote.responses.create.assert_called_once()

    def test_permanent_retrieve_error_is_terminal_and_does_not_resubmit(self):
        from openai import NotFoundError
        assessment = self.start()
        process_assessment(assessment.pk)
        self.remote.responses.retrieve.side_effect = NotFoundError(
            "Missing", response=HTTPResponse(404, request=Request("GET", "https://api.openai.com")), body=None,
        )
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "failed")
        self.remote.responses.create.assert_called_once()

    def test_schema_rejects_unmatched_evidence_and_mitigation_references(self):
        assessment = self.start()
        result = result_fixture()
        result["permissions"]["findings"] = [{
            "title": "Admin permission", "details": "Unknown", "status": "not_verified", "severity": "unknown",
            "verification": "unverified", "evidence_ids": ["made-up"], "identifier": None,
        }]
        with self.assertRaisesRegex(ValueError, "unknown evidence"):
            validate_assessment(assessment, completed_payload(result))
        result = result_fixture()
        result["mitigations"] = [{"description": "Restrict access", "risk_ids": ["made-up"], "mandatory": True}]
        with self.assertRaisesRegex(ValueError, "unknown risk"):
            validate_assessment(assessment, completed_payload(result))

    def test_information_request_and_resubmission_invalidate_old_assessment(self):
        assessment = self.start()
        self.client.post(reverse("admin-request-information", args=[self.application.pk]), {"reason": "Confirm version."})
        self.application.refresh_from_db()
        self.assertIsNone(self.application.ActiveAssessment_id)
        self.assertFalse(self.application.ReviewStarted)
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "superseded")
        self.sdk.assert_not_called()
        self.client.post(reverse("user-application-edit", args=[self.application.pk]), {
            "Website": "https://vendor.example", "ApplicationPurpose": "New purpose", "BusinessJustification": "Needed",
        })
        new, created = start_assessment(self.application.pk)
        self.assertTrue(created)
        self.assertNotEqual(new.pk, assessment.pk)
        self.assertEqual(new.InputSnapshot["submission"]["ApplicationPurpose"], "New purpose")

    def test_completion_during_information_request_cannot_restore_superseded_results(self):
        assessment = self.start()

        def complete_while_information_changes(**kwargs):
            self.client.post(reverse("admin-request-information", args=[self.application.pk]), {"reason": "Confirm intended use."})
            return response(completed_payload())

        self.remote.responses.create.side_effect = complete_while_information_changes
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.application.refresh_from_db()
        self.assertEqual(assessment.Status, "superseded")
        self.assertIsNone(assessment.Result)
        self.assertIsNone(self.application.ActiveAssessment_id)

    def test_worker_does_not_submit_changed_input(self):
        assessment = self.start()
        self.application.ApplicationPurpose = "Changed use case"
        self.application.save(update_fields=["ApplicationPurpose"])
        process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "failed")
        self.assertIn("details changed", assessment.Error)
        self.sdk.assert_not_called()

    def test_policy_and_web_source_references_are_checked(self):
        policy = EvalDocuments.objects.create(PolicyName="Policy", DocumentFile="policy.pdf", OpenAIFileID="file-policy", VectorStoreStatus="ready")
        assessment = self.start()
        result = result_fixture()
        result["evidence"] = [{"id": "e1", "title": "Policy", "source_type": "policy", "url": None,
                               "file_id": "file-policy", "policy_id": policy.pk, "policy_version": "1", "section": "2",
                               "publication_date": None, "verification": "verified", "details": "Actual policy requirement"}]
        result["policy_compliance"] = [{"policy_id": policy.pk, "file_id": "file-policy", "policy_name": "Policy",
                                        "policy_version": "1", "section": "2", "requirement": "No external uploads",
                                        "status": "noncompliant", "details": "Conflict", "evidence_ids": ["e1"]}]
        payload = completed_payload(result)
        payload["output"][0]["results"] = [{"file_id": "file-policy"}]
        validated, _ = validate_assessment(assessment, payload)
        self.assertEqual(validated["policy_compliance"][0]["status"], "noncompliant")
        payload["output"][0]["results"] = []
        with self.assertRaisesRegex(ValueError, "not verified"):
            validate_assessment(assessment, payload)
        result["evidence"][0].update(file_id=None, policy_id=None, url="https://invented.example")
        payload = completed_payload(result)
        payload["output"][0]["results"] = [{"file_id": "file-policy"}]
        with self.assertRaisesRegex(ValueError, "URL was not returned"):
            validate_assessment(assessment, payload)

    def test_schema_rejects_missing_categories_out_of_range_and_unapproved_scores(self):
        assessment = self.start()
        for change in (lambda data: data.pop("privacy"), lambda data: data["risk_rating"].update(score=101),
                       lambda data: data["risk_rating"].update(score=50)):
            result = result_fixture()
            change(result)
            with self.assertRaises(ValueError):
                validate_assessment(assessment, completed_payload(result))
        payload = completed_payload()
        payload["output"] = payload["output"][1:]
        with self.assertRaisesRegex(ValueError, "did not search"):
            validate_assessment(assessment, payload)
        result = result_fixture()
        result["policy_compliance"] = []
        with self.assertRaisesRegex(ValueError, "not verified"):
            validate_assessment(assessment, completed_payload(result))

    def test_submission_changes_cannot_be_finalized_or_silently_overwritten(self):
        assessment = self.complete()
        self.application.Notes = "Different use case"
        self.application.save(update_fields=["Notes"])
        page = self.client.post(self.review_url, {"action": "decide", "PolicyConflict": "False", "Decision": "Approved"})
        self.assertEqual(page.status_code, 409)
        self.application.refresh_from_db()
        self.assertFalse(self.application.isReviewed)
        self.client.post(self.start_url, {"retry": "1"})
        self.application.refresh_from_db()
        self.assertNotEqual(self.application.ActiveAssessment_id, assessment.pk)

    def test_sdk_http_contract_and_worker_resume(self):
        assessment = self.start()
        requests = []

        def respond(request):
            requests.append(request)
            if request.method == "POST":
                body = json.loads(request.read())
                self.assertEqual(body["text"]["format"]["schema"], AssessmentResult.model_json_schema())
                self.assertEqual(body["metadata"]["assessment_id"], str(assessment.pk))
                return HTTPResponse(200, json={"id": "resp-test", "object": "response", "status": "queued", "output": []})
            return HTTPResponse(200, json={"object": "response", **completed_payload()})

        def client(**kwargs):
            return RealOpenAI(**kwargs, http_client=HTTPClient(transport=MockTransport(respond)))

        with patch("app.ai_assessments.OpenAI", side_effect=client):
            call_command("assessment_worker", once=True, stdout=StringIO())
            AIAssessment.objects.filter(pk=assessment.pk).update(NextPollAt=timezone.now() - timedelta(seconds=1))
            call_command("assessment_worker", once=True, stdout=StringIO())
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "completed")
        self.assertEqual([(r.method, r.url.path) for r in requests], [("POST", "/v1/responses"), ("GET", "/v1/responses/resp-test")])

    def test_sdk_polling_retains_policy_and_web_evidence_without_correction(self):
        policy = EvalDocuments.objects.create(
            PolicyName="Policy", DocumentFile="policy.pdf", OpenAIFileID="file-policy", VectorStoreStatus="ready",
        )
        assessment = self.start()
        result = result_fixture()
        result["evidence"] = [
            {"id": "p1", "title": "Policy", "source_type": "policy", "url": None,
             "file_id": "file-policy", "policy_id": policy.pk, "policy_version": "1", "section": "2",
             "publication_date": None, "verification": "verified", "details": "Actual policy requirement"},
            {"id": "w1", "title": "Vendor security", "source_type": "vendor", "url": "https://vendor.example/security",
             "file_id": None, "policy_id": None, "policy_version": None, "section": None,
             "publication_date": None, "verification": "vendor_claim", "details": "Vendor security information"},
        ]
        result["policy_compliance"][0].update(
            policy_id=policy.pk, file_id="file-policy", policy_name="Policy", evidence_ids=["p1"],
        )
        result["vendor_security"]["findings"] = [{
            "title": "Vendor security", "details": "Vendor security information", "status": "not_verified",
            "severity": "unknown", "verification": "vendor_claim", "evidence_ids": ["w1"], "identifier": None,
        }]
        requests = []

        def respond(request):
            requests.append(request)
            if request.method == "POST":
                return HTTPResponse(200, json={"id": "resp-test", "object": "response", "status": "queued", "output": []})
            included = request.url.params.get_list("include[]")
            payload = completed_payload(result)
            # Stored search results are omitted unless retrieval explicitly requests them.
            payload["output"][0]["results"] = (
                [{"file_id": "file-policy"}] if "file_search_call.results" in included else None
            )
            payload["output"].insert(0, {
                "id": "ws-test", "type": "web_search_call", "status": "completed",
                "action": {"type": "search", "sources": (
                    [{"type": "url", "url": "https://vendor.example/security"}]
                    if "web_search_call.action.sources" in included else []
                )},
            })
            return HTTPResponse(200, json={"object": "response", **payload})

        def client(**kwargs):
            return RealOpenAI(**kwargs, http_client=HTTPClient(transport=MockTransport(respond)))

        with patch("app.ai_assessments.OpenAI", side_effect=client):
            process_assessment(assessment.pk)
            process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "completed")
        self.assertEqual(assessment.Error, "")
        self.assertEqual(assessment.CorrectionAttempts, 0)
        self.assertFalse(assessment.CorrectionPending)
        self.assertEqual(assessment.Result, result)
        self.assertEqual(assessment.ToolEvidence["file_ids"], ["file-policy"])
        self.assertEqual(assessment.ToolEvidence["urls"], ["https://vendor.example/security"])
        self.assertEqual([r.method for r in requests], ["POST", "GET"])

    def test_sdk_correction_chain_retrieves_new_source_and_keeps_existing_policy_search(self):
        assessment = self.start()
        requests = []

        def respond(request):
            requests.append(request)
            if request.method == "POST":
                body = json.loads(request.read())
                if len(requests) == 1:
                    self.assertNotIn("previous_response_id", body)
                    return HTTPResponse(200, json={"object": "response", **citation_payload()})
                self.assertEqual(body["previous_response_id"], "resp-test")
                self.assertEqual(body["instructions"], assessment.Instructions)
                self.assertEqual(body["text"]["format"]["schema"], AssessmentResult.model_json_schema())
                return HTTPResponse(200, json={"id": "resp-fixed", "object": "response", "status": "queued", "output": []})
            payload = citation_payload("https://new-source.example/security", "resp-fixed", include_sources=False)
            payload["output"].insert(0, {
                "id": "ws-new", "type": "web_search_call", "status": "completed",
                "action": {"type": "search", "sources": [{"type": "url", "url": "https://new-source.example/security"}]},
            })
            return HTTPResponse(200, json={"object": "response", **payload})

        def client(**kwargs):
            return RealOpenAI(**kwargs, http_client=HTTPClient(transport=MockTransport(respond)))

        with patch("app.ai_assessments.OpenAI", side_effect=client):
            for _ in range(3):
                process_assessment(assessment.pk)
        assessment.refresh_from_db()
        self.assertEqual(assessment.Status, "completed")
        self.assertEqual(assessment.ToolEvidence["urls"], ["https://new-source.example/security", "https://vendor.example/security"])
        self.assertEqual(assessment.CorrectionAttempts, 1)
        self.assertEqual([(r.method, r.url.path) for r in requests], [
            ("POST", "/v1/responses"), ("POST", "/v1/responses"), ("GET", "/v1/responses/resp-fixed"),
        ])


class ToolEvidenceTests(SimpleTestCase):
    def test_source_titles_and_all_retrieved_urls_survive_corrections(self):
        original = _tool_evidence({"output": [
            {"type": "file_search_call", "status": "completed", "results": [{"file_id": "file-policy"}]},
            {"type": "web_search_call", "status": "completed", "action": {"type": "search", "sources": [
                {"url": "https://vendor.example/privacy/", "title": "Privacy summary"},
                {"url": "https://vendor.example/releases", "title": "Release Notes"},
            ]}},
            {"type": "message", "content": [{"type": "output_text", "annotations": [
                {"type": "url_citation", "url": "https://vendor.example/privacy#terms", "title": "Privacy Policy"},
            ]}]},
        ]})
        correction = _tool_evidence({"output": [
            {"type": "web_search_call", "status": "completed", "action": {"type": "search", "sources": [
                {"url": "https://vendor.example/privacy"},
            ]}},
            {"type": "web_search_call", "status": "completed", "action": {
                "type": "open_page", "url": "https://vendor.example/subprocessors",
            }},
        ]})
        tools = _merge_tool_evidence(original, correction)
        self.assertEqual(tools["urls"], [
            "https://vendor.example/privacy", "https://vendor.example/releases", "https://vendor.example/subprocessors",
        ])
        self.assertEqual(tools["url_titles"], {
            "https://vendor.example/privacy": "Privacy Policy", "https://vendor.example/releases": "Release Notes",
        })
        self.assertEqual(tools["file_ids"], ["file-policy"])
        self.assertTrue(tools["searched_policies"])


class AssessmentStartupTests(SimpleTestCase):
    def test_server_parent_loads_key_and_owns_one_worker(self):
        with patch.dict(os.environ, {"RUN_MAIN": ""}), patch("sys.argv", ["manage.py", "runserver"]), \
                patch("subprocess.run", return_value=SimpleNamespace(stdout="test-key")) as decrypt, \
                patch("subprocess.Popen") as spawn, patch("django.core.management.execute_from_command_line"):
            runpy.run_path("manage.py", run_name="__main__")
            decrypt.assert_called_once()
            spawn.assert_called_once()
            self.assertEqual(spawn.call_args.args[0][-1], "assessment_worker")
            self.assertEqual(os.environ["OPENAI_API_KEY"], "test-key")
            spawn.return_value.terminate.assert_called_once()
            spawn.return_value.wait.assert_called_once()

    def test_reloader_and_migrations_do_not_spawn_another_worker(self):
        for argv, run_main in ((["manage.py", "runserver"], "true"), (["manage.py", "migrate"], "")):
            with self.subTest(argv=argv), patch.dict(os.environ, {"RUN_MAIN": run_main}), patch("sys.argv", argv), \
                    patch("subprocess.run") as decrypt, patch("subprocess.Popen") as spawn, \
                    patch("django.core.management.execute_from_command_line"):
                runpy.run_path("manage.py", run_name="__main__")
                decrypt.assert_not_called()
                spawn.assert_not_called()

    def test_failed_decryption_stops_startup_before_worker_creation(self):
        import subprocess
        with patch.dict(os.environ, {"RUN_MAIN": ""}), patch("sys.argv", ["manage.py", "runserver"]), \
                patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "powershell")), \
                patch("subprocess.Popen") as spawn, patch("django.core.management.execute_from_command_line") as execute:
            with self.assertRaisesRegex(SystemExit, "Could not load the encrypted"):
                runpy.run_path("manage.py", run_name="__main__")
            spawn.assert_not_called()
            execute.assert_not_called()
