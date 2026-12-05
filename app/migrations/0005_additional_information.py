from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("app", "0004_evaldocuments"),
    ]

    operations = [
        migrations.AddField(
            model_name="submittedapplications",
            name="NeedsAdditionalInformation",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="submittedapplications",
            name="AdditionalInformationReason",
            field=models.TextField(blank=True, null=True),
        ),
    ]
