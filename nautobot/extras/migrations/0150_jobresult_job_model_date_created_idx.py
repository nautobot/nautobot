from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("extras", "0149_archived_log_models"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="jobresult",
            index=models.Index(fields=["job_model", "-date_created"], name="extras_jr_jobrcreate_idx"),
        ),
    ]
