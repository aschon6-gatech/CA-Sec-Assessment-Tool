from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.apps import apps
from django.core.management import call_command
from django.db.models.signals import post_migrate
from django.test import TestCase, override_settings

from .default_policies import POLICY_FILENAME, POLICY_NAME, POLICY_SOURCE, POLICY_STORAGE_NAME
from .models import EvalDocuments


class DefaultPolicyTests(TestCase):
    def setUp(self):
        EvalDocuments.objects.all().delete()
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.media_root = Path(directory.name)
        settings = override_settings(MEDIA_ROOT=directory.name)
        settings.enable()
        self.addCleanup(settings.disable)

    def migrate_finished(self):
        app_config = apps.get_app_config("app")
        post_migrate.send(
            sender=app_config, app_config=app_config, apps=apps, using="default",
            verbosity=0, interactive=False, plan=[],
        )

    def test_migrations_restore_policy_and_reuse_existing_pdf_after_rebuild(self):
        self.migrate_finished()
        document = EvalDocuments.objects.get()
        self.assertEqual(document.PolicyName, POLICY_NAME)
        self.assertEqual(document.DocumentFile.name, POLICY_STORAGE_NAME)
        self.assertEqual(document.VectorStoreStatus, "pending")
        self.assertEqual(Path(document.DocumentFile.path).read_bytes(), POLICY_SOURCE.read_bytes())

        self.migrate_finished()
        self.assertEqual(EvalDocuments.objects.count(), 1)
        document.delete()
        self.migrate_finished()
        self.assertEqual(EvalDocuments.objects.get().DocumentFile.name, POLICY_STORAGE_NAME)
        self.assertEqual(len(list(self.media_root.rglob("*.pdf"))), 1)

    def test_existing_upload_is_preserved_without_duplicate_or_status_reset(self):
        document = EvalDocuments.objects.create(
            PolicyName="Asset Management Policy", DocumentFile=POLICY_FILENAME.replace(".pdf", "_uploaded.pdf"),
            OpenAIFileID="file-existing", VectorStoreStatus="ready",
        )
        self.migrate_finished()
        document.refresh_from_db()
        self.assertEqual(EvalDocuments.objects.count(), 1)
        self.assertEqual(document.PolicyName, "Asset Management Policy")
        self.assertEqual(document.OpenAIFileID, "file-existing")
        self.assertEqual(document.VectorStoreStatus, "ready")
        self.assertFalse(list(self.media_root.rglob("*.pdf")))

    def test_worker_indexes_restored_policy_once_and_polls_assessments(self):
        self.migrate_finished()

        def indexed(document):
            document.OpenAIFileID = "file-default"
            document.VectorStoreStatus = "ready"
            document.save(update_fields=["OpenAIFileID", "VectorStoreStatus"])

        with patch("app.policy_vector_store.add_policy_to_vector_store", side_effect=indexed) as upload, \
                patch("app.management.commands.assessment_worker.poll_assessments") as poll:
            call_command("assessment_worker", once=True, stdout=StringIO())
            call_command("assessment_worker", once=True, stdout=StringIO())
        upload.assert_called_once()
        self.assertEqual(poll.call_count, 2)
        self.assertEqual(EvalDocuments.objects.get().VectorStoreStatus, "ready")

    def test_index_failure_retains_policy_and_does_not_stop_assessment_polling(self):
        self.migrate_finished()
        with patch("app.policy_vector_store.add_policy_to_vector_store", side_effect=RuntimeError("Unavailable")), \
                patch("app.default_policies.logger"), \
                patch("app.management.commands.assessment_worker.poll_assessments") as poll:
            call_command("assessment_worker", once=True, stdout=StringIO())
        poll.assert_called_once()
        self.assertEqual(EvalDocuments.objects.count(), 1)
