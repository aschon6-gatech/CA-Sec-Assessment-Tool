from django.apps import AppConfig
from django.db.models.signals import post_migrate


class AssessorConfig(AppConfig):
    name = "app"

    def ready(self):
        from .default_policies import seed_default_policy

        post_migrate.connect(seed_default_policy, sender=self, dispatch_uid="app.seed_default_policy")
