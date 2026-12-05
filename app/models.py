from django.db import models
from django.utils.crypto import salted_hmac
from django.utils import timezone


DEPARTMENT_CHOICES = [
    ("Software Development", "Software Development"),
    ("Product Management", "Product Management"),
    ("IT Support", "IT Support"),
    ("Information Security", "Information Security"),
    ("Quality Assurance", "Quality Assurance"),
    ("Sales", "Sales"),
    ("Marketing", "Marketing"),
    ("Human Resources", "Human Resources"),
    ("Finance", "Finance"),
    ("Operations", "Operations"),
]

REVIEW_CHOICES = [
    ("Approved", "Approved"),
    ("Conditonally Approved", "Conditionally Approved"),
    ("Rejected", "Rejected"),
]

class SubmittedApplications(models.Model):
    SubmitterName = models.CharField(max_length=200)
    SubmitterDepartment = models.CharField(max_length=200, choices=DEPARTMENT_CHOICES)
    ApplicationName = models.CharField(max_length=200)
    Website = models.URLField(blank=True, null=True)
    DownloadLink = models.URLField(blank=True, null=True)
    ApplicationPurpose = models.TextField()
    BusinessJustification = models.TextField()
    Notes = models.TextField(blank=True, null=True)
    SubmittedDateTime = models.DateTimeField(auto_now_add=True)
    ReviewerName = models.CharField(max_length=200, blank=True, null=True)
    Decision = models.CharField(max_length=30, null=True, choices=REVIEW_CHOICES)
    DecisionDateTime = models.DateTimeField(blank=True, null=True)
    Rationale = models.TextField(blank=True, null=True)
    SupportingInformation = models.TextField(blank=True, null=True)
    Findings = models.TextField(blank=True, null=True)
    ReviewStarted = models.BooleanField(default=False)
    ActiveAssessment = models.ForeignKey(
        "AIAssessment", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    isReviewed = models.BooleanField(default=False)
    NeedsAdditionalInformation = models.BooleanField(default=False)
    AdditionalInformationReason = models.TextField(blank=True, null=True)
    AdditionalInformationRequestedDateTime = models.DateTimeField(blank=True, null=True)
    PolicyConflict = models.BooleanField(blank=True, null=True)
    RelatedPolicy = models.ForeignKey(
        "EvalDocuments",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
    )

class EvalDocuments(models.Model):
    PolicyName = models.CharField(max_length=200)
    DocumentFile = models.FileField(upload_to="", max_length=500)
    OpenAIFileID = models.CharField(max_length=255, blank=True, default="")
    VectorStoreStatus = models.CharField(
        max_length=20,
        choices=[
            ("pending", "Not indexed"),
            ("ready", "Ready for agent"),
            ("error", "Upload failed"),
            ("delete_error", "Deletion failed"),
        ],
        default="pending",
    )

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.PolicyName


class AIAssessment(models.Model):
    MAX_CORRECTION_ATTEMPTS = 2
    STATUS_CHOICES = [
        ("waiting", "Waiting to send to OpenAI"),
        ("submitting", "Sending to OpenAI"),
        ("queued", "Queued by OpenAI"),
        ("in_progress", "AI assessment in progress"),
        ("completed", "Ready for Final Review"),
        ("failed", "Assessment failed"),
        ("incomplete", "Assessment incomplete"),
        ("cancelled", "Assessment cancelled"),
        ("refused", "Assessment refused"),
        ("invalid", "Assessment validation failed"),
        ("superseded", "Replaced by updated submission"),
    ]
    Application = models.ForeignKey(SubmittedApplications, on_delete=models.CASCADE, related_name="assessments")
    Status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="waiting", db_index=True)
    ResponseID = models.CharField(max_length=255, blank=True, default="")
    Model = models.CharField(max_length=100)
    SchemaVersion = models.CharField(max_length=20, default="1")
    Instructions = models.TextField()
    InputSnapshot = models.JSONField(default=dict)
    PolicySnapshot = models.JSONField(default=list)
    VectorStoreID = models.CharField(max_length=255)
    StartedAt = models.DateTimeField(default=timezone.now)
    SentAt = models.DateTimeField(null=True, blank=True)
    CompletedAt = models.DateTimeField(null=True, blank=True)
    ElapsedSeconds = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    Result = models.JSONField(null=True, blank=True)
    ReviewedSections = models.JSONField(default=list, blank=True)
    ToolEvidence = models.JSONField(default=dict)
    CorrectionAttempts = models.PositiveSmallIntegerField(default=0)
    CorrectionPending = models.BooleanField(default=False)
    Error = models.TextField(blank=True, default="")
    NextPollAt = models.DateTimeField(null=True, blank=True, db_index=True)
    LeaseUntil = models.DateTimeField(null=True, blank=True)
    LeaseToken = models.CharField(max_length=40, blank=True, default="")

    @property
    def is_running(self):
        return self.Status in ("waiting", "submitting", "queued", "in_progress")

    @property
    def can_retry(self):
        return self.Status in ("failed", "incomplete", "cancelled", "refused", "invalid")

    @property
    def can_recover(self):
        return self.Status == "invalid" and bool(self.ResponseID) and self.CorrectionAttempts < self.MAX_CORRECTION_ATTEMPTS

    @property
    def elapsed_seconds(self):
        if self.ElapsedSeconds is not None:
            return self.ElapsedSeconds
        return max(0, ((self.CompletedAt or timezone.now()) - self.StartedAt).total_seconds())


class AdminPortalAuth(models.Model):
    username = models.CharField(max_length=200)
    password = models.CharField(max_length=200)

    def get_session_auth_hash(self):
        return salted_hmac(
            "app.AdminPortalAuth.get_session_auth_hash",
            self.password,
            algorithm="sha256",
        ).hexdigest()
