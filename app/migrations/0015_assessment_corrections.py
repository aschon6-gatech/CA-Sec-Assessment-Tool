from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("app", "0014_ai_assessments")]

    operations = [
        migrations.AddField(
            model_name="aiassessment", name="CorrectionAttempts",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="aiassessment", name="CorrectionPending",
            field=models.BooleanField(default=False),
        ),
    ]
