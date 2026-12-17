"""Deliberately paired plan/schedule reconciliation fixture (isolated, no bill writes).

The service only compares explicitly supplied plan observations and schedule
rows for one explicit pairing/project. It never scans private/ PDFs or matches
unrelated documents by label alone.
"""
from __future__ import annotations

from decimal import Decimal


def _revision_key(row):
    revision = row.get("revision")
    if isinstance(revision, (int, float)) and not isinstance(revision, bool):
        return (1, float(revision))
    if isinstance(revision, str) and revision.strip():
        text = revision.strip()
        try:
            return (1, float(text))
        except ValueError:
            return (2, text)
    return (0, "")


def _is_current(row):
    if "is_current" in row and row["is_current"] is not None:
        return bool(row["is_current"])
    return True


def reconcile_schedule(plan_observations, schedule_rows, *, project_id, pair_id, paired_schedule_documents=None):
    """Reconcile plan totals against paired schedule rows.

    Plan observations are per-floor counts (``floor_key``, ``tag``, ``count``).
    Repeated observations for one floor are deduplicated to the current/latest
    revision, so three repeated floors of 4 give 12 once. Schedule counts are
    summed only from rows explicitly paired to ``pair_id``/``project_id`` (and
    to ``paired_schedule_documents`` when supplied). A blank schedule count is
    ``unknown``, never zero. Other projects' rows are ignored.
    """
    project_id = str(project_id)
    pair_id = str(pair_id)
    paired_docs = set(paired_schedule_documents) if paired_schedule_documents is not None else None

    ignored = []
    floors: dict[tuple[str, str], list[dict]] = {}
    for row in plan_observations or []:
        if str(row.get("project_id")) != project_id or str(row.get("pair_id")) != pair_id:
            ignored.append({"source": "plan", "row": row, "reason": "other_project_or_pair"})
            continue
        tag = str(row.get("tag") or "").strip().upper()
        floor_key = str(row.get("floor_key") or row.get("floor_id") or "").strip()
        if not tag or not floor_key:
            ignored.append({"source": "plan", "row": row, "reason": "missing_tag_or_floor"})
            continue
        try:
            count = int(row.get("count"))
        except (TypeError, ValueError):
            ignored.append({"source": "plan", "row": row, "reason": "invalid_count"})
            continue
        if count < 0:
            ignored.append({"source": "plan", "row": row, "reason": "negative_count"})
            continue
        floors.setdefault((tag, floor_key), []).append(row)

    # Deduplicate repeated observations of one floor/tag by current + latest revision.
    plan_by_tag: dict[str, dict] = {}
    for (tag, floor_key), rows in floors.items():
        eligible = [row for row in rows if _is_current(row)] or rows
        chosen = max(
            eligible,
            key=lambda row: (
                _revision_key(row),
                str(row.get("sheet_id") or ""),
            ),
        )
        entry = plan_by_tag.setdefault(tag, {"tag": tag, "total": 0, "floors": []})
        entry["total"] += int(chosen.get("count") or 0)
        entry["floors"].append(
            {
                "floor_key": floor_key,
                "count": int(chosen.get("count") or 0),
                "sheet_id": chosen.get("sheet_id"),
                "revision": chosen.get("revision"),
                "deduplicated_observations": len(rows),
            }
        )

    schedule_by_tag: dict[str, dict] = {}
    for row in schedule_rows or []:
        if str(row.get("project_id")) != project_id or str(row.get("pair_id")) != pair_id:
            ignored.append({"source": "schedule", "row": row, "reason": "other_project_or_pair"})
            continue
        document_id = row.get("document_id") or row.get("schedule_id") or row.get("drawing_id")
        if paired_docs is not None and str(document_id) not in paired_docs:
            ignored.append({"source": "schedule", "row": row, "reason": "unpaired_document"})
            continue
        tag = str(row.get("tag") or "").strip().upper()
        if not tag:
            ignored.append({"source": "schedule", "row": row, "reason": "missing_tag"})
            continue
        entry = schedule_by_tag.setdefault(tag, {"tag": tag, "total": 0, "blank": False, "rows": 0})
        entry["rows"] += 1
        raw = row.get("count")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            entry["blank"] = True
            continue
        try:
            value = int(raw)
        except (TypeError, ValueError):
            entry["blank"] = True
            continue
        entry["total"] += value

    items = []
    discrepancies = []
    for tag in sorted(plan_by_tag):
        plan = plan_by_tag[tag]
        schedule = schedule_by_tag.get(tag)
        if schedule is None:
            schedule_total = None
            status = "no_schedule"
            delta = None
            discrepancy = None
        elif schedule["blank"]:
            schedule_total = None
            status = "unknown"
            delta = None
            discrepancy = None
        else:
            schedule_total = schedule["total"]
            delta = plan["total"] - schedule_total
            if delta == 0:
                status = "matched"
                discrepancy = None
            else:
                status = "discrepancy"
                discrepancy = {
                    "tag": tag,
                    "plan_total": plan["total"],
                    "schedule_total": schedule_total,
                    "delta": delta,
                    "direction": "plan_higher" if delta > 0 else "schedule_higher",
                    "message": f"{tag}: plan count {plan['total']} differs from schedule count {schedule_total} by {delta:+d}.",
                }
                discrepancies.append(discrepancy)
        items.append(
            {
                "tag": tag,
                "plan_total": plan["total"],
                "floors": plan["floors"],
                "schedule_total": schedule_total,
                "status": status,
                "delta": delta,
                "discrepancy": discrepancy,
            }
        )
    return {
        "project_id": project_id,
        "pair_id": pair_id,
        "items": items,
        "discrepancies": discrepancies,
        "discrepancy_count": len(discrepancies),
        "ignored_rows": ignored,
        "matched_by": "explicit project_id + pair_id" + (" + paired schedule document" if paired_docs is not None else ""),
    }
