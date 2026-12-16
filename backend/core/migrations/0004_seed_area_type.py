"""Seed the area (closed polygon) classification used for polygon takeoff."""
from django.db import migrations


def seed(apps, schema_editor):
    EntityType = apps.get_model("core", "EntityType")
    EntityType.objects.get_or_create(
        code="AREA",
        defaults={
            "name": "Area",
            "category": "area",
            "default_unit": "No.",
            "description": "Manually traced closed polygon; area not inferred",
            "is_system": True,
        },
    )


def unseed(apps, schema_editor):
    apps.get_model("core", "EntityType").objects.filter(code="AREA", is_system=True).delete()


class Migration(migrations.Migration):
    dependencies = [("core", "0003_sheet_floor_area_category")]
    operations = [migrations.RunPython(seed, unseed)]
