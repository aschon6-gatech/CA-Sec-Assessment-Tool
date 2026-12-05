from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("app", "0006_additional_information_requested_datetime"),
    ]

    operations = [
        migrations.AddField(
            model_name="submittedapplications",
            name="PolicyConflict",
            field=models.BooleanField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="submittedapplications",
            name="RelatedPolicy",
            field=models.ForeignKey(
                to="app.evaldocuments",
                on_delete=django.db.models.deletion.SET_NULL,
                blank=True,
                null=True,
            ),
        ),
    ]
