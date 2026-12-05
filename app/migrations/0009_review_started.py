from django.db import migrations, models


def mark_existing_drafts(apps, schema_editor):
    applications = apps.get_model("app", "SubmittedApplications")
    for application in applications.objects.filter(isReviewed=False).iterator():
        if (
            application.PolicyConflict is True
            or application.RelatedPolicy_id is not None
            or (application.SupportingInformation or "").strip()
            or (application.Findings or "").strip()
        ):
            applications.objects.filter(pk=application.pk).update(ReviewStarted=True)


class Migration(migrations.Migration):
    dependencies = [
        ("app", "0008_review_supporting_information_findings"),
    ]

    operations = [
        migrations.AddField(
            model_name="submittedapplications",
            name="ReviewStarted",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(mark_existing_drafts, migrations.RunPython.noop),
    ]
