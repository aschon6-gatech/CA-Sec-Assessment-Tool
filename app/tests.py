from datetime import timedelta
from pathlib import Path

from django.contrib.auth.hashers import make_password
from django.contrib.staticfiles import finders
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from .models import AdminPortalAuth, EvalDocuments, SubmittedApplications
from .ai_assessments import start_assessment
from .test_ai_assessments import result_fixture
from .templatetags.assessment_display import assessment_anchor


class UserPortalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        SubmittedApplications.objects.all().delete()
        cls.first = SubmittedApplications.objects.create(
            SubmitterName="Taylor",
            SubmitterDepartment="IT Support",
            ApplicationName="First App",
            ApplicationPurpose="Testing",
            BusinessJustification="Needed for work",
        )
        cls.second = SubmittedApplications.objects.create(
            SubmitterName="Jordan",
            SubmitterDepartment="Finance",
            ApplicationName="Second App",
            ApplicationPurpose="Reporting",
            BusinessJustification="Needed for reporting",
            ReviewerName="Reviewer",
            Decision="Approved",
            Rationale="Meets requirements",
            isReviewed=True,
        )
        SubmittedApplications.objects.filter(pk=cls.first.pk).update(
            SubmittedDateTime=timezone.now() - timedelta(days=1),
        )
        cls.first.refresh_from_db()

    def test_landing_page_links_to_user_portal(self):
        response = self.client.get(reverse("landing"))
        self.assertContains(response, reverse("user-portal"))
        self.assertNotContains(response, "Submit Application")
        css_file = Path(finders.find("css/main.css"))
        self.assertContains(response, f"/static/css/main.css?v={css_file.stat().st_mtime_ns}")

    def test_portal_lists_applications_newest_first_with_requested_fields(self):
        response = self.client.get(reverse("user-portal"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Requestor Name")
        self.assertContains(response, "App Name")
        self.assertContains(response, "Submitted Date")
        self.assertContains(response, "Status")
        self.assertContains(response, "Pending Review")
        self.assertContains(response, "Approved")
        self.assertContains(response, reverse("assessment-form"))
        self.assertQuerySetEqual(response.context["applications"], [self.second, self.first])
        self.assertContains(response, reverse("user-application-detail", args=[self.second.pk]))

    def test_detail_has_back_button_and_review_without_admin_action(self):
        response = self.client.get(reverse("user-application-detail", args=[self.second.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Back to User Portal")
        self.assertContains(response, "Meets requirements")
        self.assertNotContains(response, "Start Review")
        self.assertEqual(
            self.client.get(reverse("user-application-detail", args=[self.first.pk])).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(reverse("admin_application_detail", args=[self.second.pk])).status_code,
            302,
        )

    def test_each_portal_column_sorts_in_both_directions(self):
        expected_orders = {
            "SubmitterName": ([self.second, self.first], [self.first, self.second]),
            "ApplicationName": ([self.first, self.second], [self.second, self.first]),
            "SubmittedDateTime": ([self.first, self.second], [self.second, self.first]),
            "status_sort": ([self.second, self.first], [self.first, self.second]),
        }
        for column, (ascending, descending) in expected_orders.items():
            with self.subTest(column=column):
                for direction, expected in (("asc", ascending), ("desc", descending)):
                    response = self.client.get(reverse("user-portal"), {
                        "sort": column,
                        "direction": direction,
                    })
                    self.assertQuerySetEqual(response.context["applications"], expected)
                    self.assertContains(response, f'aria-sort="{"ascending" if direction == "asc" else "descending"}"')

    def test_submission_returns_to_portal_and_appears_in_list(self):
        response = self.client.post(reverse("assessment-form"), {
            "SubmitterName": "Morgan",
            "SubmitterDepartment": "Marketing",
            "ApplicationName": "New App",
            "ApplicationPurpose": "Design",
            "BusinessJustification": "Needed for work",
        }, follow=True)
        self.assertRedirects(response, reverse("user-portal"))
        self.assertContains(response, "New App")
        self.assertContains(response, "Saved.")

    def _sign_in_admin(self):
        admin = AdminPortalAuth.objects.create(
            username="portal-test-admin",
            password=make_password("example-password"),
        )
        session = self.client.session
        session["admin_portal_id"] = admin.pk
        session["admin_portal_hash"] = admin.get_session_auth_hash()
        session.save()

    def _ready_ai_assessment(self):
        with override_settings(OPENAI_POLICY_VECTOR_STORE_ID="vs-test"):
            assessment, _ = start_assessment(self.first.pk)
        assessment.Status = "completed"
        assessment.Result = result_fixture()
        assessment.CompletedAt = timezone.now()
        assessment.ElapsedSeconds = 1
        assessment.save()
        self.first.refresh_from_db()

    def test_additional_information_request_and_resubmission(self):
        request_url = reverse("admin-request-information", args=[self.first.pk])
        self.assertEqual(self.client.post(request_url, {"reason": "Add the vendor website."}).status_code, 302)
        self.first.refresh_from_db()
        self.assertFalse(self.first.NeedsAdditionalInformation)

        self._sign_in_admin()
        response = self.client.get(reverse("admin_application_detail", args=[self.first.pk]))
        self.assertContains(response, "Need Additional Information")
        self.assertContains(response, "Start Review")

        response = self.client.post(request_url, {"reason": "Add the vendor website."})
        self.assertRedirects(response, reverse("admin_application_detail", args=[self.first.pk]))
        self.first.refresh_from_db()
        self.assertTrue(self.first.NeedsAdditionalInformation)
        self.assertEqual(self.first.AdditionalInformationReason, "Add the vendor website.")
        self.assertIsNotNone(self.first.AdditionalInformationRequestedDateTime)
        self.assertNotContains(
            self.client.get(reverse("admin_application_detail", args=[self.first.pk])),
            "Start Review",
        )

        admin_landing = self.client.get(reverse("admin-landing"))
        self.assertContains(admin_landing, "Needs Additional Information")
        self.assertContains(admin_landing, "Requested Date and Time")
        self.assertQuerySetEqual(admin_landing.context["information_applications"], [self.first])
        self.assertQuerySetEqual(admin_landing.context["unreviewed_applications"], [])
        self.assertContains(admin_landing, "information_sort=SubmitterName")
        self.assertContains(admin_landing, "information_sort=AdditionalInformationRequestedDateTime")

        portal = self.client.get(reverse("user-portal"))
        self.assertContains(portal, "Needs Additional Information")
        self.assertContains(portal, "Add the vendor website.")
        self.assertContains(portal, "information-requests-dialog")

        edit_url = reverse("user-application-edit", args=[self.first.pk])
        edit_page = self.client.get(edit_url)
        self.assertContains(edit_page, "Add the vendor website.")
        self.assertNotContains(edit_page, 'name="SubmitterName"')
        self.assertNotContains(edit_page, 'name="SubmitterDepartment"')
        self.assertNotContains(edit_page, 'name="ApplicationName"')

        response = self.client.post(edit_url, {
            "SubmitterName": "Changed Name",
            "SubmitterDepartment": "Marketing",
            "ApplicationName": "Changed App",
            "Website": "https://vendor.example.com/",
            "DownloadLink": "https://vendor.example.com/download/",
            "ApplicationPurpose": "Updated purpose",
            "BusinessJustification": "Updated justification",
            "Notes": "More context",
        }, follow=True)
        self.assertRedirects(response, reverse("user-portal"))
        self.assertContains(response, "Application resubmitted.")
        self.first.refresh_from_db()
        self.assertEqual(self.first.SubmitterName, "Taylor")
        self.assertEqual(self.first.SubmitterDepartment, "IT Support")
        self.assertEqual(self.first.ApplicationName, "First App")
        self.assertEqual(self.first.Website, "https://vendor.example.com/")
        self.assertEqual(self.first.ApplicationPurpose, "Updated purpose")
        self.assertFalse(self.first.NeedsAdditionalInformation)
        self.assertGreater(self.first.SubmittedDateTime, self.second.SubmittedDateTime)
        self.assertNotContains(response, "information-requests-dialog")
        self.assertEqual(self.client.get(edit_url).status_code, 404)

        admin_landing = self.client.get(reverse("admin-landing"))
        self.assertQuerySetEqual(admin_landing.context["information_applications"], [])
        self.assertQuerySetEqual(admin_landing.context["unreviewed_applications"], [self.first])
        self.assertContains(
            self.client.get(reverse("admin_application_detail", args=[self.first.pk])),
            "Start Review",
        )

    def test_only_unreviewed_applications_can_be_flagged_and_requested_edits_must_be_valid(self):
        self._sign_in_admin()
        request_url = reverse("admin-request-information", args=[self.first.pk])
        response = self.client.post(request_url, {"reason": "   "})
        self.assertEqual(response.status_code, 400)
        self.first.refresh_from_db()
        self.assertFalse(self.first.NeedsAdditionalInformation)
        self.assertEqual(
            self.client.post(reverse("admin-request-information", args=[self.second.pk]), {
                "reason": "More details",
            }).status_code,
            404,
        )
        edit_url = reverse("user-application-edit", args=[self.first.pk])
        self.assertEqual(self.client.get(edit_url).status_code, 404)

        self.client.post(request_url, {"reason": "Please explain the business need."})
        response = self.client.post(edit_url, {
            "ApplicationPurpose": "Updated",
            "BusinessJustification": "",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This field is required.")
        self.first.refresh_from_db()
        self.assertTrue(self.first.NeedsAdditionalInformation)
        self.assertEqual(self.first.ApplicationPurpose, "Testing")

    def test_policy_conflict_true_requires_uploaded_policy(self):
        review_url = reverse("admin_review_app", args=[self.first.pk])
        self.assertRedirects(self.client.get(review_url), reverse("admin-login"))
        self._sign_in_admin()
        self._ready_ai_assessment()
        policy = EvalDocuments.objects.create(
            PolicyName="Example Policy",
            DocumentFile="example-policy.pdf",
        )

        response = self.client.get(review_url)
        self.assertContains(response, "Policy conflict")
        self.assertContains(response, "Example Policy")
        self.assertContains(response, 'type="radio"')
        self.assertEqual(response.context["form"]["PolicyConflict"].value(), "False")
        self.assertContains(response, 'name="Decision"')
        self.assertContains(response, 'id="decision-dialog"')
        self.assertContains(response, 'id="make-decision"')
        self.assertLess(response.content.index(b"Save Review Details"), response.content.index(b"Make Decision"))
        dialog_start = response.content.index(b'<dialog class="decision-dialog"')
        dialog_end = response.content.index(b"</dialog>")
        for field_name in (b'name="Decision"', b'name="Rationale"'):
            self.assertLess(dialog_start, response.content.index(field_name))
            self.assertLess(response.content.index(field_name), dialog_end)
        self.assertContains(response, 'name="SupportingInformation"')
        self.assertContains(response, 'name="Findings"')
        response = self.client.post(review_url, {"PolicyConflict": "True", "Decision": "Approved", "action": "decide"})
        self.assertContains(response, "Select an uploaded policy when Policy conflict is True.")
        self.first.refresh_from_db()
        self.assertIsNone(self.first.PolicyConflict)

        response = self.client.post(review_url, {
            "PolicyConflict": "True",
            "RelatedPolicy": policy.pk,
            "Decision": "Approved",
            "action": "decide",
            "SupportingInformation": "Vendor documentation and testing notes.",
            "Findings": "No unresolved issues were found.",
        }, follow=True)
        self.assertRedirects(response, f"{reverse('admin-landing')}?reviewed_sort=DecisionDateTime")
        self.assertContains(response, "Review completed.")
        self.assertContains(response, '<details class="panel reviewed" open>')
        self.assertTrue(response.context["reviewed_sort_active"])
        self.first.refresh_from_db()
        self.assertIs(self.first.PolicyConflict, True)
        self.assertEqual(self.first.RelatedPolicy, policy)
        self.assertEqual(self.first.Decision, "Approved")
        self.assertEqual(self.first.SupportingInformation, "Vendor documentation and testing notes.")
        self.assertEqual(self.first.Findings, "No unresolved issues were found.")
        self.assertFalse(self.first.Rationale)
        self.assertTrue(self.first.isReviewed)
        self.assertEqual(self.first.ReviewerName, "portal-test-admin")
        self.assertIsNotNone(self.first.DecisionDateTime)
        self.assertQuerySetEqual(response.context["reviewed_applications"], [self.first, self.second])
        self.assertQuerySetEqual(response.context["unreviewed_applications"], [])
        self.assertEqual(self.client.get(review_url).status_code, 404)
        reviewed_detail = self.client.get(reverse("admin_application_detail", args=[self.first.pk]))
        self.assertContains(reviewed_detail, "Vendor documentation and testing notes.")
        self.assertContains(reviewed_detail, "No unresolved issues were found.")

        self.second.PolicyConflict = True
        self.second.RelatedPolicy = policy
        self.second.save(update_fields=["PolicyConflict", "RelatedPolicy"])
        self.assertContains(
            self.client.get(reverse("user-application-detail", args=[self.second.pk])),
            "Example Policy",
        )

    def test_policy_conflict_false_clears_policy_and_flagged_requests_cannot_be_reviewed(self):
        self._sign_in_admin()
        self._ready_ai_assessment()
        policy = EvalDocuments.objects.create(
            PolicyName="Example Policy",
            DocumentFile="example-policy.pdf",
        )
        self.first.PolicyConflict = True
        self.first.RelatedPolicy = policy
        self.first.save(update_fields=["PolicyConflict", "RelatedPolicy"])
        review_url = reverse("admin_review_app", args=[self.first.pk])

        self.first.NeedsAdditionalInformation = True
        self.first.save(update_fields=["NeedsAdditionalInformation"])
        self.assertEqual(self.client.get(review_url).status_code, 404)
        self.assertEqual(self.client.post(review_url, {"PolicyConflict": "False"}).status_code, 404)
        self.first.NeedsAdditionalInformation = False
        self.first.save(update_fields=["NeedsAdditionalInformation"])

        response = self.client.post(review_url, {
            "PolicyConflict": "False",
            "RelatedPolicy": policy.pk,
            "Decision": "Rejected",
            "action": "decide",
        })
        self.assertContains(response, "Enter a rationale for this decision.")
        self.first.refresh_from_db()
        self.assertFalse(self.first.isReviewed)

        response = self.client.post(review_url, {
            "PolicyConflict": "False",
            "RelatedPolicy": policy.pk,
            "Decision": "Rejected",
            "action": "decide",
            "Rationale": "The application does not meet policy requirements.",
            "Findings": "The application does not meet policy requirements.",
        })
        self.assertRedirects(response, f"{reverse('admin-landing')}?reviewed_sort=DecisionDateTime")
        self.first.refresh_from_db()
        self.assertIs(self.first.PolicyConflict, False)
        self.assertIsNone(self.first.RelatedPolicy)
        self.assertEqual(self.first.Decision, "Rejected")
        self.assertEqual(self.first.Rationale, "The application does not meet policy requirements.")
        self.assertTrue(self.first.isReviewed)
        self.assertIsNotNone(self.first.DecisionDateTime)
        self.assertQuerySetEqual(
            self.client.get(reverse("admin-landing")).context["reviewed_applications"],
            [self.first, self.second],
        )
        self.assertEqual(self.client.get(review_url).status_code, 404)

    def test_conditional_approval_requires_rationale(self):
        self._sign_in_admin()
        self._ready_ai_assessment()
        review_url = reverse("admin_review_app", args=[self.first.pk])
        response = self.client.post(review_url, {
            "PolicyConflict": "False",
            "Decision": "Conditonally Approved",
            "action": "decide",
            "Rationale": "   ",
            "Findings": "The vendor needs to sign the data agreement.",
        })
        self.assertContains(response, "Enter a rationale for this decision.")
        self.first.refresh_from_db()
        self.assertFalse(self.first.isReviewed)

        response = self.client.post(review_url, {
            "PolicyConflict": "False",
            "Decision": "Conditonally Approved",
            "action": "decide",
            "Rationale": "Approved if the vendor signs the data agreement.",
            "Findings": "The vendor needs to sign the data agreement.",
        })
        self.assertRedirects(response, f"{reverse('admin-landing')}?reviewed_sort=DecisionDateTime")
        self.first.refresh_from_db()
        self.assertTrue(self.first.isReviewed)
        self.assertEqual(self.first.Rationale, "Approved if the vendor signs the data agreement.")

    def test_review_sections_start_collapsed_and_final_decision_disabled(self):
        self._sign_in_admin()
        self._ready_ai_assessment()
        response = self.client.get(reverse("admin_review_app", args=[self.first.pk]))
        sections = response.context["assessment_sections"]
        self.assertEqual(sections[0]["key"], "application")
        self.assertEqual(sections[1]["key"], "risk_rating")
        self.assertContains(
            response,
            '<details class="assessment-section assessment-box" data-review-section=',
            count=len(sections) - 1,
        )
        for section in sections[1:]:
            self.assertContains(response, f'data-review-section="{section["key"]}" data-reviewed="false">')
            self.assertContains(response, f'<span class="assessment-section-title">{section["title"]}</span>')
        self.assertContains(
            response,
            '<span class="assessment-review-status" data-review-status data-reviewed="false">UNREVIEWED</span>',
            count=len(sections) - 1,
        )
        self.assertContains(response, '<fieldset id="final-decision-fields" disabled')
        self.assertContains(response, 'id="make-decision" type="button" disabled')
        self.assertContains(response, '/static/js/admin_review_app.js?v=')

        detail = self.client.get(reverse("admin_application_detail", args=[self.first.pk]))
        self.assertNotContains(detail, 'data-review-section')

    def test_links_list_includes_uncited_sources_and_does_not_require_review(self):
        self._sign_in_admin()
        self._ready_ai_assessment()
        assessment = self.first.ActiveAssessment
        assessment.Result["evidence"] = [
            {"id": "privacy", "url": "https://vendor.example/privacy/#terms", "title": "Privacy & Data"},
            {"id": "duplicate", "url": "https://vendor.example/privacy", "title": "Duplicate privacy source"},
        ]
        assessment.ToolEvidence = {
            "urls": [
                "https://vendor.example/privacy", "https://vendor.example/releases",
                "https://vendor.example/subprocessors", "javascript:alert(1)",
            ],
            "url_titles": {"https://vendor.example/releases": "Release Notes"},
        }
        assessment.save(update_fields=["Result", "ToolEvidence"])

        response = self.client.get(reverse("admin_review_app", args=[self.first.pk]))
        self.assertEqual(len(response.context["assessment_links"]), 3)
        self.assertContains(
            response,
            '<li><a href="https://vendor.example/privacy/#terms" target="_blank" rel="noopener noreferrer">Privacy &amp; Data</a></li>',
            html=True,
        )
        self.assertContains(response, '>Release Notes</a>')
        self.assertContains(response, '>subprocessors (vendor.example)</a>')
        html = response.content.decode()
        start = html.index('<details class="assessment-section assessment-box assessment-links"')
        block = html[start:html.index("</details>", start)]
        self.assertIn('<summary id="assessment-links-heading"><span class="assessment-section-title">Assessment Links</span></summary>', block)
        self.assertNotIn(" open", block.partition(">")[0])
        self.assertNotIn("data-review-section", block)
        self.assertNotIn("data-review-status", block)
        self.assertNotIn("javascript:", block)
        self.assertNotIn("Duplicate privacy source", block)
        self.assertLess(html.index('data-review-section="mitigations"'), start)
        self.assertLess(start, html.index('data-review-section="limitations"'))
        self.assertContains(
            response, '<details class="assessment-section assessment-box" data-review-section=',
            count=len(response.context["assessment_sections"]) - 1,
        )
        self.assertEqual(self.client.post(reverse("admin-review-section", args=[self.first.pk]), {
            "assessment_id": assessment.pk, "section": "links",
        }).status_code, 400)

        detail = self.client.get(reverse("admin_application_detail", args=[self.first.pk]))
        self.assertContains(detail, '<summary id="assessment-links-heading"><span class="assessment-section-title">Assessment Links</span></summary>')
        self.assertContains(detail, '<details class="assessment-section assessment-box assessment-links" aria-labelledby="assessment-links-heading">')
        self.assertContains(detail, '>Release Notes</a>')
        self.assertNotContains(detail, "data-review-section")

    def test_risk_and_evidence_references_link_to_unique_entries_on_both_pages(self):
        self._sign_in_admin()
        self._ready_ai_assessment()
        assessment = self.first.ActiveAssessment
        shared_id = "shared / A & B"
        assessment.Result["evidence"] = [{"id": shared_id, "title": "Supporting document", "details": "Source details"}]
        assessment.Result["risks"] = [{
            "id": shared_id, "title": "Identified risk", "details": "Risk details", "evidence_ids": [shared_id],
        }]
        assessment.Result["privacy"]["findings"] = [{
            "title": "Privacy finding", "details": "Finding details", "evidence_ids": [shared_id],
        }]
        assessment.Result["mitigations"] = [{"description": "Mitigate this risk", "risk_ids": [shared_id]}]
        assessment.save(update_fields=["Result"])
        evidence_anchor = assessment_anchor(shared_id, "evidence")
        risk_anchor = assessment_anchor(shared_id, "risks")

        for view in ("admin_review_app", "admin_application_detail"):
            with self.subTest(view=view):
                page = self.client.get(reverse(view, args=[self.first.pk]))
                self.assertContains(
                    page, f'<a href="#{evidence_anchor}" data-assessment-reference>{escape(shared_id)}</a>',
                    count=2, html=True,
                )
                self.assertContains(
                    page, f'<a href="#{risk_anchor}" data-assessment-reference>{escape(shared_id)}</a>',
                    count=1, html=True,
                )
                self.assertContains(page, f'id="{evidence_anchor}" tabindex="-1" data-assessment-target', count=1)
                self.assertContains(page, f'id="{risk_anchor}" tabindex="-1" data-assessment-target', count=1)
                self.assertContains(page, '/static/js/assessment_navigation.js?v=')
        assessment.refresh_from_db()
        self.assertEqual(assessment.ReviewedSections, [])

    def test_section_review_progress_is_saved_and_restored_on_return(self):
        self._sign_in_admin()
        self._ready_ai_assessment()
        assessment = self.first.ActiveAssessment
        progress_url = reverse("admin-review-section", args=[self.first.pk])
        review_url = reverse("admin_review_app", args=[self.first.pk])
        for key in ("risk_rating", "policy_compliance", "risk_rating"):
            response = self.client.post(progress_url, {"assessment_id": assessment.pk, "section": key})
            self.assertEqual(response.status_code, 200)
        assessment.refresh_from_db()
        self.assertEqual(assessment.ReviewedSections, ["risk_rating", "policy_compliance"])

        self.client.get(reverse("admin-landing"))
        returning_client = Client()
        returning_client.cookies = self.client.cookies.copy()
        page = returning_client.get(review_url)
        sections = page.context["assessment_sections"]
        self.assertEqual([section["key"] for section in sections if section["reviewed"]], assessment.ReviewedSections)
        self.assertContains(page, 'data-reviewed="true">REVIEWED</span>', count=2)
        self.assertContains(page, 'data-reviewed="false">UNREVIEWED</span>', count=len(sections) - 3)
        self.assertContains(page, f'data-assessment-id="{assessment.pk}"')

        for section in sections[1:]:
            self.assertEqual(returning_client.post(progress_url, {
                "assessment_id": assessment.pk, "section": section["key"],
            }).status_code, 200)
        page = returning_client.get(review_url)
        self.assertTrue(all(section["reviewed"] for section in page.context["assessment_sections"][1:]))
        self.assertNotContains(page, '>UNREVIEWED</span>')
        self.first.refresh_from_db()
        self.assertFalse(self.first.isReviewed)
        self.assertFalse(self.first.Findings)

    def test_section_review_saving_rejects_unauthorized_or_outdated_requests(self):
        progress_url = reverse("admin-review-section", args=[self.first.pk])
        self.assertRedirects(self.client.post(progress_url), reverse("admin-login"))
        self._sign_in_admin()
        self.assertEqual(self.client.get(progress_url).status_code, 405)
        self.assertEqual(self.client.post(progress_url).status_code, 409)
        self._ready_ai_assessment()
        assessment = self.first.ActiveAssessment
        for key in ("application", "unknown", ""):
            self.assertEqual(self.client.post(progress_url, {
                "assessment_id": assessment.pk, "section": key,
            }).status_code, 400)
        self.assertEqual(self.client.post(progress_url, {
            "assessment_id": assessment.pk + 1, "section": "risk_rating",
        }).status_code, 409)
        self.first.Notes = "Updated submission"
        self.first.save(update_fields=["Notes"])
        self.assertEqual(self.client.post(progress_url, {
            "assessment_id": assessment.pk, "section": "risk_rating",
        }).status_code, 409)
        assessment.refresh_from_db()
        self.assertEqual(assessment.ReviewedSections, [])

    def test_new_assessment_starts_with_no_reviewed_sections(self):
        self._sign_in_admin()
        self._ready_ai_assessment()
        original = self.first.ActiveAssessment
        original.ReviewedSections = ["risk_rating"]
        original.save(update_fields=["ReviewedSections"])
        self.first.Notes = "Changed requirements"
        self.first.save(update_fields=["Notes"])
        with override_settings(OPENAI_POLICY_VECTOR_STORE_ID="vs-test"):
            replacement, created = start_assessment(self.first.pk, retry=True)
        self.assertTrue(created)
        replacement.Status = "completed"
        replacement.Result = result_fixture()
        replacement.save()
        page = self.client.get(reverse("admin_review_app", args=[self.first.pk]))
        self.assertTrue(all(not section["reviewed"] for section in page.context["assessment_sections"]))
        self.assertNotContains(page, 'data-reviewed="true">REVIEWED</span>')
        original.refresh_from_db()
        self.assertEqual(original.ReviewedSections, ["risk_rating"])
        self.assertEqual(replacement.ReviewedSections, [])

    def test_final_decision_requires_nonblank_findings_but_drafts_do_not(self):
        self._sign_in_admin()
        self._ready_ai_assessment()
        review_url = reverse("admin_review_app", args=[self.first.pk])
        for findings in (None, "", " \n\t "):
            for decision in ("Approved", "Rejected", "Conditonally Approved"):
                with self.subTest(findings=findings, decision=decision):
                    data = {
                        "action": "decide", "PolicyConflict": "False",
                        "Decision": decision, "Rationale": "Review completed.",
                    }
                    if findings is not None:
                        data["Findings"] = findings
                    response = self.client.post(review_url, data)
                    self.assertFormError(response.context["form"], "Findings", "This field is required.")
                    self.first.refresh_from_db()
                    self.assertFalse(self.first.isReviewed)
                    self.assertIsNone(self.first.DecisionDateTime)

        response = self.client.post(review_url, {
            "action": "save", "PolicyConflict": "False",
            "SupportingInformation": "Vendor documentation reviewed.", "Findings": "   ",
        })
        self.assertRedirects(response, reverse("admin-landing"))
        self.first.refresh_from_db()
        self.assertTrue(self.first.ReviewStarted)
        self.assertFalse(self.first.isReviewed)
        self.assertFalse(self.first.Findings)

    def test_review_can_be_saved_without_decision_and_completed_later(self):
        self._sign_in_admin()
        self._ready_ai_assessment()
        review_url = reverse("admin_review_app", args=[self.first.pk])
        response = self.client.post(review_url, {
            "PolicyConflict": "False",
            "Decision": "",
            "action": "decide",
        })
        self.assertContains(response, "This field is required.")
        self.assertTrue(response.context["show_decision_dialog"])
        self.first.refresh_from_db()
        self.assertFalse(self.first.isReviewed)

        response = self.client.post(review_url, {
            "PolicyConflict": "False",
            "Decision": "Rejected",
            "Rationale": "This should not be submitted with a draft.",
            "action": "save",
            "SupportingInformation": "Vendor documentation reviewed.",
            "Findings": "Need to check the license terms.",
        }, follow=True)
        self.assertRedirects(response, reverse("admin-landing"))
        self.assertContains(response, "Review draft saved.")
        self.first.refresh_from_db()
        self.assertFalse(self.first.isReviewed)
        self.assertTrue(self.first.ReviewStarted)
        self.assertFalse(self.first.Decision)
        self.assertFalse(self.first.Rationale)
        self.assertIsNone(self.first.DecisionDateTime)
        self.assertFalse(self.first.ReviewerName)
        self.assertQuerySetEqual(response.context["unreviewed_applications"], [])
        self.assertQuerySetEqual(response.context["ready_applications"], [self.first])
        self.assertContains(response, "Ready for Final Review")
        self.assertContains(response, "ready_sort=SubmitterName")
        self.assertContains(response, f'data-href="{review_url}"')
        self.assertContains(self.client.get(reverse("user-portal")), "Ready for Final Review")
        self.assertContains(
            self.client.get(reverse("admin_application_detail", args=[self.first.pk])),
            "Ready for Final Review",
        )

        resumed = self.client.get(review_url)
        self.assertEqual(resumed.status_code, 200)
        self.assertContains(resumed, "Vendor documentation reviewed.")
        self.assertContains(resumed, "Need to check the license terms.")

        response = self.client.post(review_url, {
            "PolicyConflict": "False",
            "Decision": "Rejected",
            "action": "decide",
            "SupportingInformation": "Vendor documentation reviewed.",
            "Findings": "Need to check the license terms.",
            "Rationale": "The licensing terms do not meet requirements.",
        }, follow=True)
        self.assertRedirects(response, f"{reverse('admin-landing')}?reviewed_sort=DecisionDateTime")
        self.first.refresh_from_db()
        self.assertTrue(self.first.isReviewed)
        self.assertEqual(self.first.Decision, "Rejected")
        self.assertEqual(self.first.SupportingInformation, "Vendor documentation reviewed.")
        self.assertEqual(self.first.Findings, "Need to check the license terms.")
        self.assertEqual(self.first.Rationale, "The licensing terms do not meet requirements.")
        self.assertQuerySetEqual(response.context["unreviewed_applications"], [])
        self.assertQuerySetEqual(response.context["started_applications"], [])
        self.assertQuerySetEqual(response.context["reviewed_applications"], [self.first, self.second])

    def test_review_save_requires_completed_ai_assessment(self):
        self._sign_in_admin()
        review_url = reverse("admin_review_app", args=[self.first.pk])
        response = self.client.post(review_url, {
            "PolicyConflict": "False",
            "action": "save",
        }, follow=True)
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "must finish successfully", status_code=409)
        self.first.refresh_from_db()
        self.assertIsNone(self.first.PolicyConflict)
        self.assertFalse(self.first.ReviewStarted)
        landing = self.client.get(reverse("admin-landing"))
        self.assertQuerySetEqual(landing.context["unreviewed_applications"], [self.first])
        self.assertQuerySetEqual(landing.context["started_applications"], [])
        self.assertContains(self.client.get(reverse("user-portal")), "Pending Review")
