"""The versioned, strict response contract used by OpenAI and the review page."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Status = Literal["compliant", "noncompliant", "partially_compliant", "not_applicable", "not_verified"]
Severity = Literal["none", "low", "medium", "high", "critical", "unknown"]
Verification = Literal["verified", "corroborated", "vendor_claim", "third_party_report", "assumption", "unverified"]


class AssessmentObject(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ApplicationIdentity(AssessmentObject):
    name: str
    vendor: str | None
    version: str | None
    website: str | None
    supported_operating_systems: list[str]
    functionality: str


class RiskRating(AssessmentObject):
    score: int | None = Field(ge=0, le=100)
    confidence: Literal["low", "medium", "high", "unknown"]
    scoring_methodology: str | None
    contributing_factors: list[str]
    explanation: str


class Evidence(AssessmentObject):
    id: str
    title: str
    source_type: Literal["policy", "vendor", "advisory", "research", "community", "other"]
    url: str | None
    file_id: str | None
    policy_id: int | None
    policy_version: str | None
    section: str | None
    publication_date: str | None
    verification: Verification
    details: str


class Finding(AssessmentObject):
    title: str
    details: str
    status: Status
    severity: Severity
    verification: Verification
    evidence_ids: list[str]
    identifier: str | None


class AssessmentSection(AssessmentObject):
    summary: str
    findings: list[Finding]


class PolicyFinding(AssessmentObject):
    policy_id: int | None
    file_id: str | None
    policy_name: str
    policy_version: str | None
    section: str | None
    requirement: str
    status: Status
    details: str
    evidence_ids: list[str]


class SecurityRisk(AssessmentObject):
    id: str
    title: str
    details: str
    severity: Severity
    likelihood: Literal["low", "medium", "high", "unknown"]
    business_impact: str
    confirmation: Literal["confirmed", "suspected"]
    evidence_ids: list[str]
    policy_ids: list[int]


class Mitigation(AssessmentObject):
    description: str
    risk_ids: list[str]
    mandatory: bool


class Limitations(AssessmentObject):
    information_gaps: list[str]
    assumptions: list[str]
    conflicting_evidence: list[str]
    technical_limitations: list[str]
    required_follow_up: list[str]


SECTION_TITLES = {
    "data_handling": "Data Classification and Handling",
    "permissions": "Application Permissions and System Access",
    "connectivity": "Internet Connectivity and Cloud Dependencies",
    "ai_capabilities": "Artificial Intelligence Capabilities",
    "privacy": "Privacy Policy Assessment",
    "vendor_security": "Vendor Security and Vulnerability Management",
    "vulnerabilities": "Known Vulnerabilities and Security History",
    "retention_residency": "Data Retention and Data Residency",
}


class AssessmentResult(AssessmentObject):
    schema_version: Literal["1"]
    application: ApplicationIdentity
    risk_rating: RiskRating
    policy_compliance: list[PolicyFinding]
    data_handling: AssessmentSection
    permissions: AssessmentSection
    connectivity: AssessmentSection
    ai_capabilities: AssessmentSection
    privacy: AssessmentSection
    vendor_security: AssessmentSection
    vulnerabilities: AssessmentSection
    evidence: list[Evidence]
    risks: list[SecurityRisk]
    mitigations: list[Mitigation]
    retention_residency: AssessmentSection
    limitations: Limitations
