import asyncio
from io import BytesIO
import unittest

import pymupdf
from fastapi import HTTPException
from starlette.datastructures import UploadFile

from main import (
    MAX_PDF_FILES,
    MAX_PDF_PAGES,
    combined_document_hash,
    extract_document,
)


def create_pdf(page_count: int, text: str) -> bytes:
    document = pymupdf.open()
    for page_number in range(page_count):
        page = document.new_page()
        if page_number == 0:
            page.insert_text((72, 72), text)
    content = document.tobytes()
    document.close()
    return content


def upload_pdf(content: bytes, filename: str) -> UploadFile:
    return UploadFile(
        filename=filename,
        file=BytesIO(content),
        size=len(content),
    )


class DocumentUploadTests(unittest.TestCase):
    def test_multiple_pdfs_are_combined_with_contiguous_page_numbers(self) -> None:
        first = create_pdf(2, "First source paper")
        second = create_pdf(3, "Second source paper")
        response = asyncio.run(extract_document(
            file=None,
            files=[
                upload_pdf(first, "first.pdf"),
                upload_pdf(second, "second.pdf"),
            ],
        ))

        self.assertEqual(response.page_count, 5)
        self.assertEqual([page.page_number for page in response.pages], [1, 2, 3, 4, 5])
        self.assertEqual(
            [page.source_filename for page in response.pages],
            ["first.pdf", "first.pdf", "second.pdf", "second.pdf", "second.pdf"],
        )
        self.assertEqual(response.source_filenames, ["first.pdf", "second.pdf"])
        self.assertIn("First source paper", response.extracted_text)
        self.assertIn("Second source paper", response.extracted_text)
        self.assertIn("[SOURCE FILE: first.pdf]\n[PAGE 1]", response.extracted_text)
        self.assertIn("[SOURCE FILE: second.pdf]\n[PAGE 3]", response.extracted_text)
        self.assertEqual(len(response.document_hash), 64)

    def test_single_file_upload_remains_compatible(self) -> None:
        content = create_pdf(1, "Single source paper")
        response = asyncio.run(extract_document(
            file=upload_pdf(content, "single.pdf"),
            files=None,
        ))

        self.assertEqual(response.page_count, 1)
        self.assertEqual(response.source_filenames, ["single.pdf"])
        self.assertEqual(response.document_hash, combined_document_hash([content]))

    def test_page_limit_applies_to_each_pdf(self) -> None:
        large_pdf = create_pdf(MAX_PDF_PAGES, "Large source paper")
        another_pdf = create_pdf(1, "Additional source paper")
        response = asyncio.run(extract_document(
            file=None,
            files=[
                upload_pdf(large_pdf, "large.pdf"),
                upload_pdf(another_pdf, "additional.pdf"),
            ],
        ))

        self.assertEqual(response.page_count, MAX_PDF_PAGES + 1)
        self.assertEqual(response.pages[-1].page_number, MAX_PDF_PAGES + 1)

    def test_pdf_over_per_file_page_limit_is_rejected(self) -> None:
        too_large = create_pdf(MAX_PDF_PAGES + 1, "Over-limit source paper")
        with self.assertRaises(HTTPException) as raised:
            asyncio.run(extract_document(
                file=None,
                files=[upload_pdf(too_large, "over-limit.pdf")],
            ))

        self.assertEqual(raised.exception.status_code, 413)
        self.assertIn(str(MAX_PDF_PAGES), raised.exception.detail)

    def test_batch_file_count_is_limited(self) -> None:
        content = create_pdf(1, "Source paper")
        with self.assertRaises(HTTPException) as raised:
            asyncio.run(extract_document(
                file=None,
                files=[
                    upload_pdf(content, f"paper-{index}.pdf")
                    for index in range(MAX_PDF_FILES + 1)
                ],
            ))

        self.assertEqual(raised.exception.status_code, 413)
        self.assertIn(str(MAX_PDF_FILES), raised.exception.detail)


if __name__ == "__main__":
    unittest.main()
