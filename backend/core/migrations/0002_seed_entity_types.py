"""Seed the classifications used by the manual takeoff workflow."""
from django.db import migrations


ENTITY_TYPES = [
    ("D01", "Door", "door", "No.", "Single door occurrence"),
    ("W01", "Window", "window", "No.", "Window occurrence"),
    ("WALL", "Wall run", "wall", "m", "Manually traced wall polyline; length not inferred"),
]


def seed(apps, schema_editor):
    EntityType = apps.get_model("core", "EntityType")
    for code, name, category, unit, description in ENTITY_TYPES:
        EntityType.objects.get_or_create(
            code=code,
            defaults={
                "name": name,
                "category": category,
                "default_unit": unit,
                "description": description,
                "is_system": True,
            },
        )


def unseed(apps, schema_editor):
    EntityType = apps.get_model("core", "EntityType")
    EntityType.objects.filter(code__in=[row[0] for row in ENTITY_TYPES], is_system=True).delete()


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]
    operations = [migrations.RunPython(seed, unseed)]
