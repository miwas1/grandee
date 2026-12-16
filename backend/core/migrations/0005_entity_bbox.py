from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0004_seed_area_type"),
    ]

    operations = [
        migrations.AddField(
            model_name="entity",
            name="bbox",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
