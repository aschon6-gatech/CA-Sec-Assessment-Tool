from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("app", "0005_additional_information"),
    ]

    operations = [
        migrations.AddField(
            model_name="submittedapplications",
            name="AdditionalInformationRequestedDateTime",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
