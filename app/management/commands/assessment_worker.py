import logging
import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections

from app.ai_assessments import poll_assessments
from app.default_policies import index_default_policy

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Send queued AI assessments and poll OpenAI for completed results."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Process due assessments once, then exit.")

    def handle(self, *args, **options):
        self.stdout.write("AI assessment worker started.")
        try:
            while True:
                close_old_connections()
                try:
                    index_default_policy()
                    poll_assessments()
                except Exception:
                    logger.exception("Assessment worker cycle failed; queued work is retained")
                    if options["once"]:
                        raise
                finally:
                    close_old_connections()
                if options["once"]:
                    return
                time.sleep(settings.ASSESSMENT_POLL_SECONDS)
        except KeyboardInterrupt:
            self.stdout.write("AI assessment worker stopped.")
