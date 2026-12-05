from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("app", "0009_review_started")]

    operations = [
        migrations.AddField(
            model_name="evaldocuments",
            name="OpenAIFileID",
            field=models.CharField(blank=True, default="", max_length=255),
        ),
        migrations.AddField(
            model_name="evaldocuments",
            name="VectorStoreStatus",
            field=models.CharField(
                choices=[
                    ("pending", "Not indexed"),
                    ("ready", "Ready for agent"),
                    ("error", "Upload failed"),
                    ("delete_error", "Deletion failed"),
                ],
                default="pending",
                max_length=20,
            ),
        ),
    ]
