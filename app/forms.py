from django import forms

from .models import EvalDocuments, SubmittedApplications


class AdminLoginForm(forms.Form):
    username = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"autocomplete": "username", "autofocus": True}),
    )
    password = forms.CharField(
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )


class AdditionalInformationRequestForm(forms.Form):
    reason = forms.CharField(
        label="Reason",
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 5}),
    )


class AssessmentForm(forms.ModelForm):
    class Meta:
        model = SubmittedApplications
        fields = [
            "SubmitterName",
            "SubmitterDepartment",
            "ApplicationName",
            "Website",
            "DownloadLink",
            "ApplicationPurpose",
            "BusinessJustification",
            "Notes",
        ]
        exclude = [
            "isReviewed",
            "SubmittedDateTime",
        ]
        labels = {
            "SubmitterName": "Requestor Name",
            "SubmitterDepartment": "Requestor Department",
            "ApplicationName": "Application Name",
            "Website": "Website",
            "DownloadLink": "Download Link Page",
            "ApplicationPurpose": "Purpose",
            "BusinessJustification": "Business Justification",
            "Notes": "Notes",
        }
        widgets = {
            "Website": forms.URLInput(attrs={"placeholder": "https://example.com"}),
            "DownloadLink": forms.URLInput(attrs={"placeholder": "https://example.com/download/application"}),
            "ApplicationPurpose": forms.Textarea(attrs={"rows": 4}),
            "BusinessJustification": forms.Textarea(attrs={"rows": 4}),
            "Notes": forms.Textarea(attrs={"rows": 4}),
        }


class AssessmentUpdateForm(AssessmentForm):
    class Meta(AssessmentForm.Meta):
        fields = [
            "Website",
            "DownloadLink",
            "ApplicationPurpose",
            "BusinessJustification",
            "Notes",
        ]


class PolicyReviewForm(forms.ModelForm):
    PolicyConflict = forms.TypedChoiceField(
        label="Policy conflict",
        choices=[("True", "True"), ("False", "False")],
        coerce=lambda value: value == "True",
        empty_value=None,
        widget=forms.RadioSelect,
    )
    Rationale = forms.CharField(
        label="Rationale",
        required=False,
        strip=True,
        widget=forms.Textarea(attrs={"rows": 5}),
    )

    class Meta:
        model = SubmittedApplications
        fields = [
            "PolicyConflict", "RelatedPolicy", "Decision", "Rationale",
            "SupportingInformation", "Findings",
        ]
        labels = {
            "RelatedPolicy": "Policy Name",
            "SupportingInformation": "Supporting Information",
            "Findings": "Findings",
        }
        widgets = {
            "SupportingInformation": forms.Textarea(attrs={"rows": 5}),
            "Findings": forms.Textarea(attrs={"rows": 5}),
        }

    def __init__(self, *args, **kwargs):
        self.require_decision = kwargs.pop("require_decision", False)
        super().__init__(*args, **kwargs)
        self.fields["RelatedPolicy"].queryset = EvalDocuments.objects.order_by("PolicyName", "id")
        self.fields["RelatedPolicy"].empty_label = "Select Policy Name"
        self.fields["Decision"].required = self.require_decision
        self.fields["Findings"].required = self.require_decision
        if not self.is_bound and self.instance.PolicyConflict is None:
            self.initial["PolicyConflict"] = "False"

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("PolicyConflict") is True and not cleaned_data.get("RelatedPolicy"):
            self.add_error("RelatedPolicy", "Select an uploaded policy when Policy conflict is True.")
        elif cleaned_data.get("PolicyConflict") is False:
            cleaned_data["RelatedPolicy"] = None
        if self.require_decision and cleaned_data.get("Decision") in ("Rejected", "Conditonally Approved") and not cleaned_data.get("Rationale"):
            self.add_error("Rationale", "Enter a rationale for this decision.")
        return cleaned_data
