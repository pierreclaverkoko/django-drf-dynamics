"""Format writers. Each writes to a local binary file object; rows are lists of cells."""

from __future__ import annotations

import csv
import io
from decimal import Decimal
from typing import IO, Any, Sequence

from . import conf
from .errors import FORMAT_UNAVAILABLE, ExportError
from .values import neutralize_formula

CONTENT_TYPES = {
    conf.FORMAT_CSV: "text/csv; charset=utf-8",
    conf.FORMAT_XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    conf.FORMAT_PDF: "application/pdf",
}


class BaseWriter:
    extension = ""

    def __init__(self, fh: IO[bytes], headers: Sequence[str], title: str = "") -> None:
        self.fh = fh
        self.headers = [neutralize_formula(h) for h in headers]
        self.title = title

    def write_row(self, row: Sequence[Any]) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    @staticmethod
    def available() -> bool:
        return True


class CsvWriter(BaseWriter):
    """Streaming CSV (UTF-8 with BOM so Excel opens accents correctly)."""

    extension = "csv"

    def __init__(self, fh: IO[bytes], headers: Sequence[str], title: str = "") -> None:
        super().__init__(fh, headers, title)
        self._text = io.TextIOWrapper(fh, encoding="utf-8-sig", newline="", write_through=True)
        self._writer = csv.writer(self._text, quoting=csv.QUOTE_MINIMAL)
        self._writer.writerow(self.headers)

    def write_row(self, row: Sequence[Any]) -> None:
        self._writer.writerow([format(c, "f") if isinstance(c, Decimal) else c for c in row])

    def close(self) -> None:
        self._text.flush()
        self._text.detach()


class XlsxWriter(BaseWriter):
    """openpyxl write-only workbook (constant memory)."""

    extension = "xlsx"

    @staticmethod
    def available() -> bool:
        try:
            import openpyxl  # noqa: F401
        except ImportError:
            return False
        return True

    def __init__(self, fh: IO[bytes], headers: Sequence[str], title: str = "") -> None:
        super().__init__(fh, headers, title)
        from openpyxl import Workbook

        self.wb = Workbook(write_only=True)
        self.ws = self.wb.create_sheet(title=(title or "Export")[:31].translate({ord(c): " " for c in "[]:*?/\\"}))
        self.ws.append(list(self.headers))

    def write_row(self, row: Sequence[Any]) -> None:
        self.ws.append([float(c) if isinstance(c, Decimal) else c for c in row])

    def close(self) -> None:
        self.wb.save(self.fh)


class PdfWriter(BaseWriter):
    """reportlab table (rows are buffered; capped by ``DRF_DYNAMICS_EXPORT_PDF_MAX_ROWS``)."""

    extension = "pdf"

    @staticmethod
    def available() -> bool:
        try:
            import reportlab  # noqa: F401
        except ImportError:
            return False
        return True

    def __init__(self, fh: IO[bytes], headers: Sequence[str], title: str = "") -> None:
        super().__init__(fh, headers, title)
        self.rows: list[list[str]] = []

    def write_row(self, row: Sequence[Any]) -> None:
        self.rows.append([format(c, "f") if isinstance(c, Decimal) else str(c) for c in row])

    def close(self) -> None:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
        from xml.sax.saxutils import escape

        styles = getSampleStyleSheet()
        cell_style = styles["BodyText"].clone("cell", fontSize=7, leading=9)
        head_style = styles["BodyText"].clone("head", fontSize=7, leading=9, textColor=colors.white, fontName="Helvetica-Bold")

        def p(text: str, style: Any) -> Any:
            return Paragraph(escape(text), style)

        data = [[p(h, head_style) for h in self.headers]] + [[p(c, cell_style) for c in r] for r in self.rows]
        table = Table(data, repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#334155")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f1f5f9")]),
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cbd5e1")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        doc = SimpleDocTemplate(self.fh, pagesize=landscape(A4), leftMargin=24, rightMargin=24, topMargin=24, bottomMargin=24, title=self.title or "Export")
        story: list[Any] = []
        if self.title:
            story += [p(self.title, styles["Heading3"]), Spacer(1, 6)]
        story.append(table)
        doc.build(story)


WRITERS: dict[str, type[BaseWriter]] = {
    conf.FORMAT_CSV: CsvWriter,
    conf.FORMAT_XLSX: XlsxWriter,
    conf.FORMAT_PDF: PdfWriter,
}


def get_writer_class(fmt: str) -> type[BaseWriter]:
    cls = WRITERS.get(fmt)
    if cls is None or not cls.available():
        raise ExportError(FORMAT_UNAVAILABLE)
    return cls
