from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("app", "0015_assessment_corrections")]

    operations = [
        migrations.AddField(
            model_name="aiassessment",
            name="ReviewedSections",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
