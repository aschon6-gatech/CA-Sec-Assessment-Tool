import logging
from pathlib import Path

from django.conf import settings
from openai import OpenAI

logger = logging.getLogger(__name__)

def get_openai_client():
    return OpenAI(api_key=settings.OPENAI_API_KEY, timeout=90.0, max_retries=1)

def policy_file_search_tool():
    store_id = settings.OPENAI_POLICY_VECTOR_STORE_ID
    return {"type": "file_search", "vector_store_ids": [store_id]}

def add_policy_to_vector_store(document):
    try:
        store_id = settings.OPENAI_POLICY_VECTOR_STORE_ID
        with get_openai_client() as client:
            with document.DocumentFile.open("rb") as source:
                uploaded = client.files.create(
                    file=(Path(document.DocumentFile.name).name, source, "application/pdf"),
                    purpose="assistants",
                )
            document.OpenAIFileID = uploaded.id
            document.save(update_fields=["OpenAIFileID"])
            indexed = client.vector_stores.files.create_and_poll(
                file_id=uploaded.id,
                vector_store_id=store_id,
                attributes={"policy_id": str(document.pk), "policy_name": document.PolicyName},
                max_wait_seconds=90,
            )
            if indexed.status != "completed":
                raise Exception("OpenAI Index Error!.")
        document.VectorStoreStatus = "ready"
        document.save(update_fields=["VectorStoreStatus"])
    except Exception as exc:
        document.VectorStoreStatus = "error"
        document.save(update_fields=["VectorStoreStatus"])
        logger.exception("Could not upload policy %s", document.pk)
        raise Exception("Could not add this policy to the OpenAI vector store.") from exc

def delete_policy(document):
    try:
        if document.OpenAIFileID:
            with get_openai_client() as client:
                result = client.files.delete(document.OpenAIFileID)
                if not result.deleted:
                    raise Exception("OpenAI did not confirm deletion.")
        if document.DocumentFile:
            document.DocumentFile.delete(save=False)
        document.delete()
    except Exception as exc:
        document.VectorStoreStatus = "delete_error"
        document.save(update_fields=["VectorStoreStatus"])
        logger.exception("Could not delete policy %s", document.pk)
        raise Exception("Could not delete this policy. The local record was kept.") from exc
