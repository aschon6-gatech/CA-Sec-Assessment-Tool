from collections.abc import Mapping
from base64 import urlsafe_b64encode

from django import template

register = template.Library()


@register.filter
def is_mapping(value):
    return isinstance(value, Mapping)


@register.filter
def is_sequence(value):
    return isinstance(value, (list, tuple))


@register.filter
def assessment_label(value):
    return str(value).replace("_", " ").title()


@register.filter
def assessment_anchor(value, kind):
    kind = {"evidence_ids": "evidence", "risk_ids": "risks"}.get(kind, kind)
    identifier = urlsafe_b64encode(str(value).encode("utf-8")).decode("ascii").rstrip("=")
    return f"assessment-{kind}-{identifier}"


@register.filter
def assessment_warning(value):
    if not isinstance(value, Mapping):
        return False
    return (
        value.get("status") in ("noncompliant", "partially_compliant")
        or value.get("severity") in ("low", "medium", "high", "critical")
        or value.get("mandatory") is True
    )


@register.filter
def assessment_unknown(value):
    return isinstance(value, Mapping) and (
        value.get("status") == "not_verified"
        or value.get("verification") in ("unverified", "assumption")
        or value.get("confidence") == "unknown"
    )
