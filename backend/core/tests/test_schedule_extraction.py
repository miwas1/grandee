"""Stage 4D: schedule extraction, strategies, guides, corrections and manual entry."""
from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from pypdf import PdfReader, PdfWriter

from core.models import Entity, ScheduleRecord, WallRun
from core.services import schedule_extraction
from core.tests.base import GrandeeAPITestCase
from grids.detection.primitives import PageFrame, Segment
from grids.synthetic import Canvas, write_pdf

W, H = 595.0, 842.0


def region_for(x0, y0, x1, y1):
    return [round((x0 - 12) / W, 6), round((y0 - 12) / H, 6), round((x1 + 12) / W, 6), round((y1 + 12) / H, 6)]


def draw_ruled_table(
    canvas: Canvas,
    rows,
    *,
    x0=80.0,
    y_top=680.0,
    col_widths=None,
    row_h=30.0,
    skip_vertical=None,
    font_size=7.0,
):
    if col_widths is None:
        col_widths = [100.0, 60.0, 60.0, 50.0, 50.0, 70.0, 70.0][: len(rows[0])]
    xs = [x0]
    for width in col_widths:
        xs.append(xs[-1] + width)
    y_bottom = y_top - row_h * len(rows)
    for row_index in range(len(rows) + 1):
        y = y_top - row_index * row_h
        canvas.line(x0, y, xs[-1], y, 0.4)
    for col_index, x in enumerate(xs):
        for row_index in range(len(rows)):
            if skip_vertical and (row_index, col_index) in skip_vertical:
                continue
            canvas.line(x, y_top - row_index * row_h, x, y_top - (row_index + 1) * row_h, 0.4)
    for row_index, row in enumerate(rows):
        cy = y_top - row_index * row_h - row_h / 2
        for col_index, text in enumerate(row):
            if text:
                canvas.text(xs[col_index] + 4, cy - 3, str(text), font_size)
    return x0, y_bottom, xs[-1], y_top


def draw_borderless_table(canvas: Canvas, rows, *, x_cols, y_top=680.0, row_h=28.0, font_size=7.0):
    for row_index, row in enumerate(rows):
        cy = y_top - row_index * row_h - row_h / 2
        for col_index, text in enumerate(row):
            if text:
                canvas.text(x_cols[col_index], cy - 3, str(text), font_size)
    return x_cols[0], y_top - row_h * len(rows), x_cols[-1] + 80, y_top


@override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=True, GRANDEE_ENABLE_TYPED_BOQ_LINKS=True)
class ScheduleExtractionBase(GrandeeAPITestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project("Schedule project")

    def upload_canvas(self, canvas: Canvas):
        upload = SimpleUploadedFile("schedule.pdf", write_pdf([canvas]), content_type="application/pdf")
        response = self.client.post(f"/api/projects/{self.project['id']}/drawings", {"file": upload})
        self.assertEqual(response.status_code, 200, response.content)
        self.sheet = response.json()["sheets"][0]
        self.sheet_id = self.sheet["id"]
        self.json_patch(
            f"/api/sheets/{self.sheet_id}",
            {"sheet_number": "A101", "floor": "Ground Floor", "revision": "A"},
        )

    def extract(self, region, **payload):
        return self.json_post(
            f"/api/sheets/{self.sheet_id}/schedule-extractions",
            {"region": region, **payload},
        )

    def records_by_mark(self, payload):
        return {row["original_mark"]: row for row in payload["records"]}


class RuledScheduleTests(ScheduleExtractionBase):
    def test_cropped_rotated_schedule_uses_the_viewer_page_frame(self):
        canvas = Canvas(W, H)
        bounds = draw_ruled_table(canvas, [["MARK", "WIDTH", "QTY"], ["D01", "900", "4"]])
        page = PdfReader(BytesIO(write_pdf([canvas]))).pages[0]
        page.cropbox.lower_left = (60, 540)
        page.cropbox.upper_right = (400, 740)
        page.rotate(270)
        output = BytesIO()
        writer = PdfWriter()
        writer.add_page(page)
        writer.write(output)
        upload = SimpleUploadedFile("cropped.pdf", output.getvalue(), content_type="application/pdf")
        uploaded = self.client.post(f"/api/projects/{self.project['id']}/drawings", {"file": upload})
        self.assertEqual(uploaded.status_code, 200, uploaded.content)
        self.sheet_id = uploaded.json()["sheets"][0]["id"]
        x0, y0, x1, y1 = bounds
        body = self.extract([(x0 - 70) / 340, (y0 - 550) / 200, (x1 - 50) / 340, (y1 - 530) / 200]).json()
        self.assertEqual(len(body["records"]), 1)
        record = body["records"][0]
        self.assertEqual((record["original_mark"], record["width_value"], record["qty"]), ("D01", "900", 4))
        mark_box = record["cell_boxes"]["mark"]
        self.assertAlmostEqual(mark_box[0], (x0 - 60) / 340, places=5)
        self.assertAlmostEqual(mark_box[1], (y0 - 540) / 200, places=5)

    def test_ruled_table_fields_explicit_zero_and_blank(self):
        canvas = Canvas(W, H)
        rows = [
            ["MARK", "WIDTH", "HEIGHT", "QTY", "UNITS", "MATERIAL", "FLOOR"],
            ["D01", "900", "2100", "0", "mm", "Timber", "Ground"],
            ["W01", "1200", "1200", "", "mm", "Aluminium", "Ground"],
            ["D02", "800", "2,100", "3", "mm", "Steel", "First"],
        ]
        x0, y0, x1, y1 = draw_ruled_table(canvas, rows)
        self.upload_canvas(canvas)
        before_entities = Entity.objects.count()
        before_walls = WallRun.objects.count()
        before_boq = self.boq(self.project["id"])
        response = self.extract(region_for(x0, y0, x1, y1))
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["strategy"], "ruled")
        self.assertEqual(len(body["records"]), 3)
        self.assertTrue(any(row["strategy"] == "ruled" and row["chosen"] for row in body["strategy_comparison"]))
        self.assertTrue(any(row["strategy"] == "text_alignment" for row in body["strategy_comparison"]))
        self.assertFalse(body["diagnostics"]["pdfplumber"]["available"])
        self.assertTrue(body["diagnostics"]["pdfplumber"]["tested"])
        self.assertFalse(body["diagnostics"]["ocr_available"])
        records = self.records_by_mark(body)
        zero = records["D01"]
        self.assertEqual(zero["qty"], 0)
        self.assertTrue(zero["qty_explicit"])
        blank = records["W01"]
        self.assertIsNone(blank["qty"])
        self.assertFalse(blank["qty_explicit"])
        self.assertEqual(blank["qty_raw"], "")
        counted = records["D02"]
        self.assertEqual(counted["qty"], 3)
        self.assertTrue(counted["qty_explicit"])
        self.assertEqual(counted["height_raw"], "2,100")
        self.assertEqual(counted["height_value"], "2100")
        self.assertEqual(zero["width_raw"], "900")
        self.assertEqual(zero["width_value"], "900")
        self.assertEqual(zero["height_raw"], "2100")
        self.assertEqual(zero["height_value"], "2100")
        self.assertEqual(zero["units"], "mm")
        self.assertEqual(zero["material"], "Timber")
        self.assertEqual(zero["floor_scope"], "Ground")
        self.assertEqual(zero["proposed_mark"], "D01")
        self.assertEqual(zero["normalised_mark"], "D01")
        self.assertEqual(zero["schedule_type"], "counted")
        self.assertEqual(zero["sheet_revision"], "A")
        self.assertEqual(zero["page_number"], 1)
        self.assertEqual(zero["region"], body["region"])
        self.assertTrue(zero["table_box"])
        self.assertTrue(zero["row_box"])
        self.assertIn("mark", zero["cell_boxes"])
        self.assertIn("qty", zero["cell_boxes"])
        self.assertTrue(zero["source_highlight"]["highlight_box"])
        self.assertEqual(body["counts"]["rows"], 3)
        self.assertEqual(body["counts"]["explicit_zero_rows"], 1)
        self.assertEqual(body["counts"]["blank_qty_rows"], 1)
        self.assertEqual(Entity.objects.count(), before_entities)
        self.assertEqual(WallRun.objects.count(), before_walls)
        self.assertEqual(self.boq(self.project["id"])["total"], before_boq["total"])
        # Cached repeat returns the same run and records.
        again = self.extract(body["region"])
        self.assertTrue(again.json()["cached"])
        self.assertEqual(again.json()["run_id"], body["run_id"])

    def test_borderless_table_uses_text_alignment(self):
        canvas = Canvas(W, H)
        rows = [
            ["MARK", "WIDTH", "HEIGHT", "QTY", "MATERIAL"],
            ["D01", "900", "2100", "2", "Timber"],
            ["W01", "1200", "1200", "1", "Aluminium"],
        ]
        x0, y0, x1, y1 = draw_borderless_table(canvas, rows, x_cols=[80, 170, 250, 330, 410])
        self.upload_canvas(canvas)
        response = self.extract(region_for(x0, y0, x1, y1))
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["strategy"], "text_alignment")
        ruled = next(row for row in body["strategy_comparison"] if row["strategy"] == "ruled")
        self.assertFalse(ruled["ok"])
        self.assertEqual(ruled["error"], "insufficient_rules")
        self.assertEqual(len(body["records"]), 2)
        records = self.records_by_mark(body)
        self.assertEqual(records["D01"]["qty"], 2)
        self.assertEqual(records["D01"]["width_raw"], "900")
        self.assertEqual(records["W01"]["material"], "Aluminium")

    def test_type_only_schedule_never_infers_count(self):
        canvas = Canvas(W, H)
        rows = [
            ["MARK", "WIDTH", "HEIGHT", "MATERIAL"],
            ["D01", "900", "2100", "Timber"],
            ["D02", "800", "2100", "Steel"],
            ["D03", "1000", "2100", "Oak"],
        ]
        x0, y0, x1, y1 = draw_ruled_table(canvas, rows, col_widths=[100, 80, 80, 120])
        self.upload_canvas(canvas)
        body = self.extract(region_for(x0, y0, x1, y1)).json()
        self.assertEqual(len(body["records"]), 3)
        for record in body["records"]:
            self.assertEqual(record["schedule_type"], "type_only")
            self.assertIsNone(record["qty"])
            self.assertFalse(record["qty_explicit"])
        self.assertEqual(body["counts"]["counted_rows"], 0)
        self.assertEqual(body["counts"]["type_only"], 3)

    def test_clipped_quantity_heading_still_maps_the_quantity_column(self):
        # CAD schedules clip a heading wider than its column: "QUANTI..".
        canvas = Canvas(W, H)
        rows = [
            ["ID", "WINDOW TYPE", "WIDTH", "HEIGHT", "SILL HEIGHT", "QUANTI.."],
            ["W01", "FIXED WINDOW", "3,000", "800", "1,800", "4"],
            ["W02", "SLIDING WINDOW", "2,000", "1,500", "1,200", "2"],
        ]
        x0, y0, x1, y1 = draw_ruled_table(canvas, rows, col_widths=[50, 110, 60, 60, 70, 50])
        self.upload_canvas(canvas)
        body = self.extract(region_for(x0, y0, x1, y1)).json()
        records = self.records_by_mark(body)
        self.assertEqual({mark: row["qty"] for mark, row in records.items()}, {"W01": 4, "W02": 2})
        self.assertEqual(records["W01"]["schedule_type"], "counted")
        self.assertEqual((records["W01"]["width_value"], records["W01"]["height_value"]), ("3000", "800"))

    def test_clipped_heading_maps_only_an_unambiguous_stem(self):
        mapped = schedule_extraction.map_header_phrase
        self.assertEqual(mapped("QUANTI.."), "qty")
        self.assertEqual(mapped("Quant\u2026"), "qty")
        self.assertEqual(mapped("DESCRIP..."), "description")
        self.assertEqual(mapped("HEIG.."), "height")
        # Without the clipping dots a stem is just an unknown heading.
        self.assertIsNone(mapped("QUANTI"))
        # "doo.." is too short; "wind.." could be the mark, material or description.
        self.assertIsNone(mapped("DOO.."))
        self.assertIsNone(mapped("WIND.."))
        # A complete heading that happens to end in dots keeps its meaning.
        self.assertEqual(mapped("QTY.."), "qty")
        self.assertEqual(mapped("DOOR.."), "mark")
        self.assertIsNone(mapped(".."))

    def test_row_with_a_mark_is_never_dropped_as_a_repeated_heading(self):
        # Two schedules side by side share one grid, so the heading row of the
        # door table also holds window data. A later row repeating two of those
        # values ("800", "4") is still a door row and must be kept.
        canvas = Canvas(W, H)
        rows = [
            ["W01", "800", "4", "MARK", "WIDTH", "QTY"],
            ["W02", "900", "2", "D01", "820", "2"],
            ["W04", "800", "4", "D04", "1000", "1"],
            ["W05", "700", "3", "D05", "820", "2"],
        ]
        x0, y0, x1, y1 = draw_ruled_table(canvas, rows, col_widths=[60, 60, 50, 60, 60, 50])
        self.upload_canvas(canvas)
        body = self.extract(region_for(x0, y0, x1, y1)).json()
        records = self.records_by_mark(body)
        self.assertEqual(sorted(records), ["D01", "D04", "D05"])
        self.assertEqual((records["D04"]["width_value"], records["D04"]["qty"]), ("1000", 1))
        self.assertEqual(body["table"]["repeated_headings"], [])

    def test_data_row_whose_cells_read_like_headings_is_kept(self):
        canvas = Canvas(W, H)
        rows = [
            ["MARK", "DESCRIPTION", "MATERIAL", "QTY"],
            ["D01", "Flush door", "Timber", "3"],
            ["D07", "Door", "Frame", "2"],
        ]
        x0, y0, x1, y1 = draw_ruled_table(canvas, rows, col_widths=[70, 120, 90, 50])
        self.upload_canvas(canvas)
        body = self.extract(region_for(x0, y0, x1, y1)).json()
        records = self.records_by_mark(body)
        self.assertEqual(sorted(records), ["D01", "D07"])
        self.assertEqual((records["D07"]["description"], records["D07"]["material"], records["D07"]["qty"]), ("Door", "Frame", 2))

    def test_restated_heading_row_is_still_skipped(self):
        canvas = Canvas(W, H)
        rows = [
            ["MARK", "WIDTH", "HEIGHT", "QTY"],
            ["D01", "900", "2100", "3"],
            ["MARK", "WIDTH", "HEIGHT", "QTY"],
            ["D02", "800", "2100", "1"],
        ]
        x0, y0, x1, y1 = draw_ruled_table(canvas, rows, col_widths=[80, 70, 70, 50])
        self.upload_canvas(canvas)
        body = self.extract(region_for(x0, y0, x1, y1)).json()
        self.assertEqual(sorted(self.records_by_mark(body)), ["D01", "D02"])
        self.assertEqual(len(body["table"]["repeated_headings"]), 1)
        self.assertIn("repeated_headings_skipped", [issue["kind"] for issue in body["table"]["issues"]])

    def test_total_row_is_reported_on_the_table_not_as_a_record(self):
        canvas = Canvas(W, H)
        rows = [
            ["ID", "WIDTH", "HEIGHT", "QUANTITY"],
            ["W01", "3,000", "800", "4"],
            ["W02", "2,000", "1,500", "2"],
            ["W03", "1,090", "1,800", "2"],
            ["", "", "", "8"],
        ]
        x0, y0, x1, y1 = draw_ruled_table(canvas, rows, col_widths=[60, 70, 70, 70])
        self.upload_canvas(canvas)
        body = self.extract(region_for(x0, y0, x1, y1)).json()
        self.assertEqual([row["original_mark"] for row in body["records"]], ["W01", "W02", "W03"])
        self.assertEqual([row["row_index"] for row in body["records"]], [0, 1, 2])
        self.assertEqual(body["counts"]["rows"], 3)
        table = body["table"]
        self.assertEqual([(row["qty"], row["texts"]) for row in table["total_rows"]], [(8, ["8"])])
        self.assertIn("total_rows_ignored", [issue["kind"] for issue in table["issues"]])
        self.assertEqual(ScheduleRecord.objects.filter(sheet_id=self.sheet_id).count(), 3)

    def test_markless_quantity_that_is_not_the_total_stays_a_flagged_record(self):
        canvas = Canvas(W, H)
        rows = [
            ["ID", "WIDTH", "HEIGHT", "QUANTITY"],
            ["W01", "3,000", "800", "4"],
            ["W02", "2,000", "1,500", "2"],
            ["", "", "", "5"],
            ["", "900", "900", "6"],
        ]
        x0, y0, x1, y1 = draw_ruled_table(canvas, rows, col_widths=[60, 70, 70, 70])
        self.upload_canvas(canvas)
        body = self.extract(region_for(x0, y0, x1, y1)).json()
        self.assertEqual([(row["original_mark"], row["qty"]) for row in body["records"]],
                         [("W01", 4), ("W02", 2), ("", 5), ("", 6)])
        self.assertEqual(body["table"]["total_rows"], [])
        for record in body["records"][2:]:
            self.assertIn("missing_mark", [issue["kind"] for issue in record["issues"]])

    def test_d01_and_d_minus_01_collision_flagged_not_merged(self):
        canvas = Canvas(W, H)
        rows = [
            ["MARK", "QTY", "WIDTH"],
            ["D01", "1", "900"],
            ["D-01", "2", "900"],
        ]
        x0, y0, x1, y1 = draw_ruled_table(canvas, rows, col_widths=[120, 80, 80])
        self.upload_canvas(canvas)
        body = self.extract(region_for(x0, y0, x1, y1)).json()
        self.assertEqual(len(body["records"]), 2)
        records = self.records_by_mark(body)
        self.assertEqual(records["D01"]["normalised_mark"], "D01")
        self.assertEqual(records["D-01"]["normalised_mark"], "D01")
        self.assertTrue(records["D01"]["mark_collision"])
        self.assertTrue(records["D-01"]["mark_collision"])
        self.assertIn("D-01", records["D01"]["collision_with"])
        self.assertIn("D01", records["D-01"]["collision_with"])
        self.assertEqual(records["D01"]["qty"], 1)
        self.assertEqual(records["D-01"]["qty"], 2)
        self.assertTrue(any(issue["kind"] == "mark_collision" for issue in records["D01"]["issues"]))

    def test_merged_cells_multi_row_header_diagram_repeated_heading_and_guides(self):
        canvas = Canvas(W, H)
        # Diagram/title above the header, then a two-row header where the top
        # header cell spans the first two columns, then data with a repeated heading.
        canvas.text(90, 760, "DOOR ELEVATION", 8)
        canvas.text(330, 760, "NTS", 6)
        rows = [
            ["", "", ""],
            ["DESCRIPTION", "", "QTY"],
            ["MARK", "WIDTH", "QTY"],
            ["D01", "900", "2"],
            ["MARK", "WIDTH", "QTY"],
            ["D02", "800", "1"],
        ]
        x0 = 80.0
        y_top = 720.0
        col_widths = [150.0, 80.0, 60.0]
        xs = [x0, x0 + 150, x0 + 230, x0 + 290]
        row_h = 28.0
        y_bottom = y_top - row_h * len(rows)
        # Top title header row: merged first two columns (no vertical guide at x=230 in row 0).
        for row_index in range(len(rows) + 1):
            y = y_top - row_index * row_h
            canvas.line(x0, y, xs[-1], y, 0.4)
        for col_index, x in enumerate(xs):
            for row_index in range(len(rows)):
                if row_index == 0 and col_index == 1:
                    continue  # merged cell across columns 0-1 in header row
                if row_index == 1 and col_index == 1:
                    continue  # still merged description header
                canvas.line(x, y_top - row_index * row_h, x, y_top - (row_index + 1) * row_h, 0.4)
        # Draw merged description text spanning the guide between col 0 and 1.
        canvas.text(195, y_top - 1.5 * row_h - 3, "DOOR DESCRIPTION", 7)
        for row_index, row in enumerate(rows):
            cy = y_top - row_index * row_h - row_h / 2
            for col_index, text in enumerate(row):
                if row_index == 0 and col_index == 0:
                    continue
                if text:
                    canvas.text(xs[col_index] + 4, cy - 3, str(text), 7)
        self.upload_canvas(canvas)
        region = region_for(x0, y_bottom, xs[-1], 770)
        body = self.extract(region, strategy="ruled").json()
        self.assertEqual(body["status"], "ok")
        table = body["table"]
        self.assertEqual(len(body["records"]), 2)
        self.assertGreaterEqual(len(table["header_rows"]), 1)
        self.assertTrue(table["diagrams_above_columns_ignored"])
        self.assertEqual(len(table["repeated_headings"]), 1)
        self.assertTrue(any(issue["kind"] == "diagrams_above_columns_ignored" for issue in table["issues"]))
        self.assertTrue(any(issue["kind"] == "repeated_headings_skipped" for issue in table["issues"]))
        self.assertTrue(table["merged_cells"])
        self.assertTrue(any(issue["kind"] == "merged_cells_detected" for issue in table["issues"]))
        records = self.records_by_mark(body)
        self.assertEqual(records["D01"]["qty"], 2)
        self.assertEqual(records["D02"]["qty"], 1)
        # Editable guides: split the merged header area with an explicit guide.
        run_id = body["run_id"]
        col_guides = table["column_guides"]
        row_guides = table["row_guides"]
        new_col = round((col_guides[0] + col_guides[1]) / 2, 6)
        guided = self.json_patch(
            f"/api/schedule-extractions/{run_id}/guides",
            {"row_guides": row_guides, "column_guides": sorted([*col_guides, new_col])},
        )
        self.assertEqual(guided.status_code, 200, guided.content)
        guided_body = guided.json()
        self.assertEqual(guided_body["strategy"], "manual_guides")
        self.assertEqual(len(guided_body["records"]), 2)

    def test_continuation_page_flagged_unsupported(self):
        canvas = Canvas(W, H)
        rows = [
            ["MARK", "QTY"],
            ["D01", "1"],
            ["W01", "2"],
        ]
        x0, y0, x1, y1 = draw_ruled_table(canvas, rows, col_widths=[120, 80])
        canvas.text(x0 + 4, y0 - 14, "CONTINUED ON NEXT SHEET", 6)
        self.upload_canvas(canvas)
        region = region_for(x0, y0 - 20, x1, y1)
        body = self.extract(region).json()
        self.assertIn("continuation_page", body["table"]["unsupported_features"])
        self.assertTrue(any(issue["kind"] == "continuation_page_unsupported" for issue in body["table"]["issues"]))
        self.assertTrue(any("continuation" in warning.lower() for warning in body["warnings"]))
        self.assertTrue(all(record["status"] == "unsupported" for record in body["records"]))


class ScheduleCorrectionTests(ScheduleExtractionBase):
    def _table_body(self):
        canvas = Canvas(W, H)
        rows = [
            ["MARK", "WIDTH", "HEIGHT", "QTY", "UNITS", "MATERIAL"],
            ["D01", "900", "2100", "1", "mm", "Timber"],
            ["W01", "1200", "1200", "", "mm", "Aluminium"],
        ]
        x0, y0, x1, y1 = draw_ruled_table(canvas, rows, col_widths=[100, 70, 70, 50, 50, 100])
        self.upload_canvas(canvas)
        return self.extract(region_for(x0, y0, x1, y1)).json()

    def test_patch_record_correction_and_collision_recompute(self):
        body = self._table_body()
        records = self.records_by_mark(body)
        record_id = records["D01"]["id"]
        patched = self.json_patch(
            f"/api/schedule-records/{record_id}",
            {
                "original_mark": "D-01",
                "qty": 0,
                "width_raw": "1000",
                "material": "Oak",
            },
        )
        self.assertEqual(patched.status_code, 200, patched.content)
        row = patched.json()
        self.assertEqual(row["original_mark"], "D-01")
        self.assertEqual(row["normalised_mark"], "D01")
        self.assertEqual(row["qty"], 0)
        self.assertTrue(row["qty_explicit"])
        self.assertEqual(row["width_raw"], "1000")
        self.assertEqual(row["width_value"], "1000")
        self.assertEqual(row["material"], "Oak")
        self.assertEqual(row["status"], "corrected")
        self.assertTrue(row["manual_corrections"])
        self.assertTrue(row["source_highlight"]["row_box"])
        # Manual record with the same canonical mark flags both rows as a collision.
        manual = self.json_post(
            f"/api/sheets/{self.sheet_id}/schedule-records",
            {"original_mark": "D01", "qty": "", "width_raw": "900", "floor_scope": "First"},
        )
        self.assertEqual(manual.status_code, 200, manual.content)
        manual_row = manual.json()
        self.assertEqual(manual_row["source"], "manual")
        self.assertEqual(manual_row["status"], "manual")
        self.assertIsNone(manual_row["qty"])
        self.assertFalse(manual_row["qty_explicit"])
        self.assertEqual(manual_row["schedule_type"], "type_only")
        self.assertTrue(manual_row["mark_collision"])
        refreshed = self.client.get(f"/api/sheets/{self.sheet_id}/schedule-records").json()["records"]
        original = next(row for row in refreshed if row["id"] == record_id)
        self.assertTrue(original["mark_collision"])
        self.assertIn("D01", original["collision_with"])

    def test_manual_column_mapping_rebuilds_records_with_source_boxes(self):
        canvas = Canvas(W, H)
        rows = [
            ["ITEM", "SIZE", "COUNT"],
            ["D01", "900", "2"],
        ]
        x0, y0, x1, y1 = draw_ruled_table(canvas, rows, col_widths=[100, 80, 80])
        self.upload_canvas(canvas)
        body = self.extract(region_for(x0, y0, x1, y1)).json()
        self.assertEqual(len(body["records"]), 1)
        self.assertEqual(body["records"][0]["width_raw"], "")
        run_id = body["run_id"]
        mapped = self.json_patch(
            f"/api/schedule-extractions/{run_id}/mapping",
            {"column_mapping": {"mark": 0, "width": 1, "qty": 2}},
        )
        self.assertEqual(mapped.status_code, 200, mapped.content)
        mapped_body = mapped.json()
        record = mapped_body["records"][0]
        self.assertEqual(record["original_mark"], "D01")
        self.assertEqual(record["width_raw"], "900")
        self.assertEqual(record["width_value"], "900")
        self.assertEqual(record["qty"], 2)
        self.assertTrue(record["qty_explicit"])
        self.assertEqual(record["schedule_type"], "counted")
        self.assertEqual(record["column_mapping"], {"mark": 0, "width": 1, "qty": 2})
        self.assertTrue(record["cell_boxes"]["width"])
        bad = self.json_patch(
            f"/api/schedule-extractions/{run_id}/mapping",
            {"column_mapping": {"mark": 99}},
        )
        self.assertEqual(bad.status_code, 400)

    def test_manual_record_validation_and_flag_off(self):
        self._table_body()
        bad = self.json_post(
            f"/api/sheets/{self.sheet_id}/schedule-records",
            {"original_mark": "D01", "qty": "abc"},
        )
        self.assertEqual(bad.status_code, 400)
        missing = self.json_post(f"/api/sheets/{self.sheet_id}/schedule-records", {"qty": "1"})
        self.assertEqual(missing.status_code, 400)
        with override_settings(GRANDEE_ENABLE_WALL_MEASUREMENTS=False):
            refused = self.json_post(
                f"/api/sheets/{self.sheet_id}/schedule-extractions",
                {"region": [0.1, 0.1, 0.5, 0.5]},
            )
            self.assertEqual(refused.status_code, 409)
            self.assertFalse(self.client.get("/api/day4/status").json()["schedule_extraction_enabled"])

    def test_ocr_only_attempted_for_unreadable_cells(self):
        # Pure extraction on image-only linework: OCR callback only runs for
        # empty cells; without OCR the cells are flagged unreadable.
        lines = []
        xs = [80.0, 200.0, 320.0]
        ys = [700.0, 660.0, 620.0]
        for y in ys:
            lines.append(Segment(xs[0], y, xs[-1], y, 0.4))
        for x in xs:
            lines.append(Segment(x, ys[-1], x, ys[0], 0.4))
        vector = SimpleNamespace(
            lines=lines,
            chars=[],
            texts=[],
            image_coverage=0.9,
            frame=PageFrame(0.0, 0.0, W, H),
        )
        sheet = SimpleNamespace(
            width_pt=W,
            height_pt=H,
            page_number=1,
            revision="A",
            floor="Ground Floor",
        )
        region = region_for(xs[0], ys[-1], xs[-1], ys[0])
        calls = []

        def fake_ocr(box):
            calls.append(box)
            if box[3] > 680:
                return {"text": "MARK" if box[0] < 150 else "QTY", "confidence": 0.8}
            return {"text": "D01" if box[0] < 150 else "2", "confidence": 0.8}

        with_ocr = schedule_extraction.extract_schedule_region(
            vector, sheet, region, strategy="ruled", ocr_fn=fake_ocr
        )
        self.assertEqual(with_ocr["status"], "ok")
        ocr_cells = [
            cell
            for row in with_ocr["table"]["rows"]
            for cell in row["cells"]
        ]
        self.assertTrue(calls)
        self.assertTrue(any(cell == "D01" for cell in ocr_cells))
        without_ocr = schedule_extraction.extract_schedule_region(
            vector, sheet, region, strategy="ruled", ocr_fn=None
        )
        issues = without_ocr["table"]["issues"]
        self.assertTrue(any(issue["kind"] == "image_only_cell_ocr_unavailable" for issue in issues))


class TransposedScheduleTests(ScheduleExtractionBase):
    def test_column_per_opening_uses_text_rules_and_preserves_source_cells(self):
        canvas = Canvas(W, H)
        rows = [
            ["Home Story", "", "", "First Floor"],
            ["Door Name", "Single", "Double", "Opening"],
            ["ID", "D01", "D02", "D03"],
            ["Quantity", "2", "", "0"],
            ["Height (mm)", "2100", "2200", "2400"],
            ["Width (mm)", "900", "1600", "1800"],
            ["Description", "Timber", "Glazed", ""],
            ["Elevation", "", "", ""],
        ]
        bounds = draw_ruled_table(canvas, rows, col_widths=[115, 85, 85, 85], skip_vertical={(0, 2)})
        canvas.text(255, 662, "Ground Floor", 7)
        # A diagram below the text fields has extra vertical and horizontal strokes.
        for x in (210, 220, 234, 278, 291):
            canvas.line(x, 448, x, 465, 0.4)
        self.upload_canvas(canvas)
        result = self.extract(region_for(*bounds))
        self.assertEqual(result.status_code, 200, result.content)
        payload = result.json()
        records = self.records_by_mark(payload)
        self.assertEqual(set(records), {"D01", "D02", "D03"})
        self.assertEqual([records[key]["qty"] for key in records], [2, None, 0])
        self.assertEqual(records["D01"]["width_value"], "900")
        self.assertEqual(records["D02"]["height_value"], "2200")
        self.assertEqual(records["D02"]["description"], "Glazed")
        self.assertEqual(records["D01"]["units"], "mm")
        self.assertEqual([records[key]["floor_scope"] for key in records], ["Ground Floor", "Ground Floor", "First Floor"])
        self.assertEqual(records["D01"]["cell_boxes"]["floor_scope"], records["D02"]["cell_boxes"]["floor_scope"])
        self.assertNotEqual(records["D02"]["cell_boxes"]["floor_scope"], records["D03"]["cell_boxes"]["floor_scope"])
        mark, qty = (records["D01"]["cell_boxes"][field] for field in ("mark", "qty"))
        self.assertEqual(mark[0], qty[0])
        self.assertGreater(mark[1], qty[1])


WINDOW_ROWS = [
    ["MARK", "WIDTH", "HEIGHT", "QTY"],
    ["W01", "1200", "1500", "2"],
    ["W02", "900", "1200", "4"],
    ["W03", "600", "600", "1"],
]
DOOR_ROWS = [
    ["MARK", "WIDTH", "HEIGHT", "QTY"],
    ["D01", "900", "2100", "3"],
    ["D02", "800", "2100", "5"],
    ["D03", "1800", "2100", "1"],
    ["D04", "700", "2100", "2"],
    ["D05", "900", "2400", "1"],
]
NARROW = [50.0, 50.0, 50.0, 40.0]


def region_around(*bounds):
    return region_for(
        min(box[0] for box in bounds),
        min(box[1] for box in bounds),
        max(box[2] for box in bounds),
        max(box[3] for box in bounds),
    )


class SeveralSchedulesInOneRegionTests(ScheduleExtractionBase):
    """A region holding two schedules must never come back as one merged table."""

    def assert_two_schedules_reported(self, body):
        self.assertEqual(body["status"], "no_table")
        self.assertIsNone(body["table"])
        self.assertEqual(body["records"], [])
        self.assertEqual(ScheduleRecord.objects.filter(run_id=body["run_id"]).count(), 0)
        self.assertTrue(any("2 schedules were found" in warning for warning in body["warnings"]), body["warnings"])
        self.assertEqual(len(body["schedule_regions"]), 2)

    def test_side_by_side_tables_are_reported_and_each_extracts_whole(self):
        canvas = Canvas(W, H)
        # Different row heights, as on real sheets: one table's rules fall
        # between the other's rows, which used to blank or drop rows.
        windows = draw_ruled_table(canvas, WINDOW_ROWS, x0=40.0, col_widths=NARROW, row_h=30.0)
        doors = draw_ruled_table(canvas, DOOR_ROWS, x0=320.0, col_widths=NARROW, row_h=22.0)
        self.upload_canvas(canvas)
        body = self.extract(region_around(windows, doors)).json()
        self.assert_two_schedules_reported(body)
        found = {(item["first_mark"], item["last_mark"], item["rows"]) for item in body["schedule_regions"]}
        self.assertEqual(found, {("W01", "W03", 3), ("D01", "D05", 5)})
        marks = set()
        for item in body["schedule_regions"]:
            single = self.extract(item["region"]).json()
            self.assertEqual(single["status"], "ok")
            self.assertEqual(single["schedule_regions"], [])
            self.assertFalse(any("schedules were found" in warning for warning in single["warnings"]))
            self.assertTrue(all(row["qty_explicit"] for row in single["records"]))
            marks.update(row["original_mark"] for row in single["records"])
        self.assertEqual(marks, {"W01", "W02", "W03", "D01", "D02", "D03", "D04", "D05"})

    def test_stacked_tables_are_reported_top_first(self):
        canvas = Canvas(W, H)
        doors = draw_ruled_table(canvas, DOOR_ROWS, x0=80.0, y_top=700.0, col_widths=NARROW, row_h=22.0)
        windows = draw_ruled_table(canvas, WINDOW_ROWS, x0=80.0, y_top=400.0, col_widths=NARROW, row_h=30.0)
        self.upload_canvas(canvas)
        body = self.extract(region_around(windows, doors)).json()
        self.assert_two_schedules_reported(body)
        self.assertEqual([item["first_mark"] for item in body["schedule_regions"]], ["D01", "W01"])

    def test_found_schedule_is_named_by_its_lowest_and_highest_mark(self):
        canvas = Canvas(W, H)
        unordered = [WINDOW_ROWS[0], WINDOW_ROWS[3], WINDOW_ROWS[1], WINDOW_ROWS[2], ["W03", "600", "900", "2"]]
        windows = draw_ruled_table(canvas, unordered, x0=40.0, col_widths=NARROW, row_h=30.0)
        doors = draw_ruled_table(canvas, DOOR_ROWS, x0=320.0, col_widths=NARROW, row_h=22.0)
        self.upload_canvas(canvas)
        body = self.extract(region_around(windows, doors)).json()
        named = {(item["first_mark"], item["last_mark"], item["rows"]) for item in body["schedule_regions"]}
        self.assertEqual(named, {("W01", "W03", 4), ("D01", "D05", 5)})

    def test_stacked_column_per_opening_schedules_are_reported(self):
        canvas = Canvas(W, H)

        def column_schedule(prefix, y_top):
            rows = [
                ["ID", f"{prefix}01", f"{prefix}02", f"{prefix}03"],
                ["Quantity", "2", "1", "4"],
                ["Height (mm)", "2100", "2200", "2400"],
                ["Width (mm)", "900", "1600", "1800"],
                ["Description", "Timber", "Glazed", "Steel"],
            ]
            return draw_ruled_table(canvas, rows, y_top=y_top, col_widths=[115, 85, 85, 85])

        doors = column_schedule("D", 720.0)
        windows = column_schedule("W", 400.0)
        self.upload_canvas(canvas)
        body = self.extract(region_around(windows, doors)).json()
        self.assert_two_schedules_reported(body)
        self.assertEqual([item["first_mark"] for item in body["schedule_regions"]], ["D01", "W01"])
        single = self.extract(body["schedule_regions"][1]["region"]).json()
        self.assertEqual(set(self.records_by_mark(single)), {"W01", "W02", "W03"})

    def test_requested_strategy_does_not_merge_two_tables_either(self):
        canvas = Canvas(W, H)
        windows = draw_ruled_table(canvas, WINDOW_ROWS, x0=40.0, col_widths=NARROW, row_h=30.0)
        doors = draw_ruled_table(canvas, DOOR_ROWS, x0=320.0, col_widths=NARROW, row_h=22.0)
        self.upload_canvas(canvas)
        for strategy in ("ruled", "text_alignment"):
            with self.subTest(strategy=strategy):
                self.assert_two_schedules_reported(
                    self.extract(region_around(windows, doors), strategy=strategy).json()
                )

    def test_border_and_revision_table_do_not_count_as_schedules(self):
        canvas = Canvas(W, H)
        canvas.rect(20, 20, W - 40, H - 40)
        doors = draw_ruled_table(canvas, DOOR_ROWS, x0=80.0, y_top=700.0, col_widths=NARROW, row_h=22.0)
        draw_ruled_table(
            canvas,
            [["NO.", "DESCRIPTION", "DATE"], ["1", "Issued for approval", "01.02.26"], ["2", "Issued for tender", "01.03.26"]],
            x0=330.0,
            y_top=200.0,
            col_widths=[40.0, 120.0, 60.0],
            row_h=20.0,
        )
        self.upload_canvas(canvas)
        # The whole sheet: the border encloses the schedule and the revision
        # table is a second ruled frame, but only one of them is a schedule.
        whole = self.extract([0.0, 0.0, 1.0, 1.0]).json()
        self.assertEqual(whole["schedule_regions"], [])
        self.assertFalse(any("schedules were found" in warning for warning in whole["warnings"]))
        single = self.extract(region_for(*doors)).json()
        self.assertEqual(set(self.records_by_mark(single)), {"D01", "D02", "D03", "D04", "D05"})
        self.assertEqual(single["schedule_regions"], [])

    def test_diagram_drawn_inside_a_table_is_not_a_schedule_and_does_not_hide_it(self):
        canvas = Canvas(W, H)
        rows = [WINDOW_ROWS[0], ["W01", "1200", "1500", "2"], ["W02", "900", "1200", "4"]]
        windows = draw_ruled_table(canvas, rows, x0=40.0, col_widths=[50.0, 50.0, 50.0, 90.0], row_h=60.0)
        # A glazing-bar sketch inside the last cell of the first data row,
        # touching none of the table's rules.
        for offset in (0.0, 12.0, 24.0):
            canvas.line(232.0, 575.0 + offset, 268.0, 575.0 + offset, 0.4)
            canvas.line(232.0 + offset * 1.5, 575.0, 232.0 + offset * 1.5, 599.0, 0.4)
        doors = draw_ruled_table(canvas, DOOR_ROWS, x0=320.0, col_widths=NARROW, row_h=22.0)
        self.upload_canvas(canvas)
        body = self.extract(region_around(windows, doors)).json()
        self.assert_two_schedules_reported(body)
        self.assertEqual(
            {(item["first_mark"], item["rows"]) for item in body["schedule_regions"]}, {("W01", 2), ("D01", 5)}
        )


class RuledFrameTests(GrandeeAPITestCase):
    settings = schedule_extraction.resolve_settings(None)

    def test_rules_that_only_line_up_stay_separate_runs(self):
        runs = schedule_extraction._rule_runs(
            [(100.0, 10.0, 60.0), (100.4, 60.0, 110.0), (100.2, 200.0, 260.0)], 2.0
        )
        self.assertEqual([(round(low), round(high)) for _, low, high in runs], [(10, 110), (200, 260)])

    def test_frames_need_three_rules_each_way_and_come_smallest_first(self):
        def grid(x0, y0, columns, rows, step):
            lines = [Segment(x0, y0 + step * i, x0 + step * columns, y0 + step * i) for i in range(rows + 1)]
            lines += [Segment(x0 + step * i, y0, x0 + step * i, y0 + step * rows) for i in range(columns + 1)]
            return lines

        vector = SimpleNamespace(lines=[*grid(10, 10, 4, 4, 40), *grid(300, 10, 2, 2, 30), *grid(450, 10, 1, 1, 50)])
        frames = schedule_extraction._ruled_frames(vector, (0, 0, 600, 400), self.settings)
        self.assertEqual([tuple(round(value) for value in frame) for frame in frames], [(300, 10, 360, 70), (10, 10, 170, 170)])
