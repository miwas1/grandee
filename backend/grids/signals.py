"""Keep entity references in step with entity edits (including undo/redo)."""
from __future__ import annotations

from django.db.models.signals import post_save
from django.dispatch import receiver

from core.models import Entity


@receiver(post_save, sender=Entity, dispatch_uid="grids.entity_references")
def entity_saved(sender, instance: Entity, raw: bool = False, update_fields=None, **kwargs) -> None:
    if raw:
        return
    # Linking to a bill row or changing notes does not move the entity.
    if update_fields is not None and not ({"x", "y", "points", "entity_type", "sheet"} & set(update_fields)):
        return
    from . import references

    references.recalculate_entity(instance)
