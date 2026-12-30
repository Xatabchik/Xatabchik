"""Minimal xlsx writer for contest ticket export. No third-party Excel library."""

import io
import zipfile


def _write_sheet(sheet, numbers):
    """Only ticket numbers can cross this boundary, never owner or payment data."""
    sheet.write(
        (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<cols><col min="1" max="1" width="22" customWidth="1"/></cols>'
            '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Номер билета</t></is></c></row>'
        ).encode()
    )
    for index, number in enumerate(numbers, 2):
        number = int(number)
        # Excel silently rounds numbers beyond 15 significant digits.
        cell = (
            f' t="inlineStr"><is><t>{number}</t></is>'
            if number >= 10**15
            else f"><v>{number}</v>"
        )
        sheet.write(f'<row r="{index}"><c r="A{index}"{cell}</c></row>'.encode())
    sheet.write(b"</sheetData></worksheet>")


def build_tickets_xlsx(numbers):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>
""",
        )
        archive.writestr(
            "_rels/.rels",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>
""",
        )
        archive.writestr(
            "xl/workbook.xml",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name="Билеты" sheetId="1" r:id="rId1"/></sheets>
</workbook>
""",
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>
""",
        )
        with archive.open("xl/worksheets/sheet1.xml", "w") as sheet:
            _write_sheet(sheet, numbers)
    return buffer.getvalue()
