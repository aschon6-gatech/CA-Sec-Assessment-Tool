import logging
from pathlib import Path

from django.core.files.base import ContentFile
from django.db import router
from django.db.models import Q

logger = logging.getLogger(__name__)

POLICY_NAME = "IT Asset Management and Software Authorization Policy"
POLICY_FILENAME = "IT_Asset_Management_and_Software_Authorization_Policy.pdf"
POLICY_SOURCE = Path(__file__).with_name("policy_defaults") / POLICY_FILENAME
POLICY_STORAGE_NAME = "defaults/" + POLICY_FILENAME


def seed_default_policy(sender, *, apps, using, **kwargs):
    """Restore the bundled policy after migrations, without requiring API access."""
    try:
        documents = apps.get_model("app", "EvalDocuments")
    except LookupError:
        return
    if not router.allow_migrate_model(using, documents):
        return
    policies = documents.objects.using(using)
    if policies.filter(
        Q(PolicyName__iexact=POLICY_NAME)
        | Q(DocumentFile__startswith=Path(POLICY_FILENAME).stem)
        | Q(DocumentFile__startswith="defaults/" + Path(POLICY_FILENAME).stem)
    ).exists():
        return

    content = POLICY_SOURCE.read_bytes()
    document = documents(PolicyName=POLICY_NAME)
    storage = document.DocumentFile.storage
    filename = POLICY_STORAGE_NAME
    reuse_file = False
    if storage.exists(filename):
        with storage.open(filename, "rb") as existing:
            reuse_file = existing.read() == content
    if not reuse_file:
        filename = storage.save(filename, ContentFile(content))
    document.DocumentFile.name = filename
    document.save(using=using)


def index_default_policy():
    """Let the API-enabled worker index a freshly restored default policy."""
    from .models import EvalDocuments
    from .policy_vector_store import add_policy_to_vector_store

    pending = EvalDocuments.objects.filter(
        DocumentFile__startswith="defaults/" + Path(POLICY_FILENAME).stem,
        VectorStoreStatus="pending",
    )
    for document in pending:
        try:
            add_policy_to_vector_store(document)
        except Exception:
            logger.exception("Default policy %s could not be indexed; the database record is retained", document.pk)
