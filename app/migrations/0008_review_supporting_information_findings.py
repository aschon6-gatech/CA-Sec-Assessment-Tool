from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("app", "0007_policy_review"),
    ]

    operations = [
        migrations.AddField(
            model_name="submittedapplications",
            name="SupportingInformation",
            field=models.TextField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="submittedapplications",
            name="Findings",
            field=models.TextField(blank=True, null=True),
        ),
    ]
