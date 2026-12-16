import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from main import BlobExtractionRequest, BlobFileReference, extract_blob_document
from test_document_upload import create_pdf


class BlobUploadTests(unittest.TestCase):
    def test_private_blob_is_extracted_and_removed(self) -> None:
        content = create_pdf(2, "Private upload paper")
        request = BlobExtractionRequest(files=[
            BlobFileReference(pathname="uploads/user_123/paper-random.pdf", filename="paper.pdf"),
        ])

        with (
            patch("main.blob.get_blob", new_callable=AsyncMock, return_value=SimpleNamespace(body=content)) as get_blob,
            patch("main.blob.delete_blob", new_callable=AsyncMock) as delete_blob,
        ):
            result = asyncio.run(extract_blob_document(request, user_id="user_123"))

        self.assertEqual(result.page_count, 2)
        self.assertEqual(result.source_filenames, ["paper.pdf"])
        get_blob.assert_awaited_once_with("uploads/user_123/paper-random.pdf", access="private")
        delete_blob.assert_awaited_once_with(["uploads/user_123/paper-random.pdf"])

    def test_blob_from_another_user_is_rejected(self) -> None:
        request = BlobExtractionRequest(files=[
            BlobFileReference(pathname="uploads/user_other/paper.pdf", filename="paper.pdf"),
        ])
        with patch("main.blob.get_blob", new_callable=AsyncMock) as get_blob:
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(extract_blob_document(request, user_id="user_123"))

        self.assertEqual(raised.exception.status_code, 403)
        get_blob.assert_not_awaited()

    def test_failed_extraction_still_removes_uploaded_blob(self) -> None:
        request = BlobExtractionRequest(files=[
            BlobFileReference(pathname="uploads/user_123/not-a-pdf.pdf", filename="not-a-pdf.pdf"),
        ])

        with (
            patch("main.blob.get_blob", new_callable=AsyncMock, return_value=SimpleNamespace(body=b"not a PDF")),
            patch("main.blob.delete_blob", new_callable=AsyncMock) as delete_blob,
        ):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(extract_blob_document(request, user_id="user_123"))

        self.assertEqual(raised.exception.status_code, 415)
        delete_blob.assert_awaited_once_with(["uploads/user_123/not-a-pdf.pdf"])


if __name__ == "__main__":
    unittest.main()
