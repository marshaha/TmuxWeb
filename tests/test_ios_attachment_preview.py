"""Static contract: every chat attachment chip previews.

Muse generated files (remote_files), history attachments and
pane upload attachments used to be share/download-only for
non-images (md showed 点击下载 and dumped into the share
sheet), while Files/RelatedFiles already previewed via
FilePreviewView. All chips now tap into that same shared
preview (image/md/html/pdf/video/text + download toolbar);
long-press keeps direct share. SwiftUI cannot run on the
Linux regression host, so this pins the wiring textually.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IOS = ROOT / "clients/ios/TmuxWeb"


class AttachmentPreviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsh = (IOS / "Views/DSHChatView.swift").read_text()
        cls.chat = (IOS / "Views/ChatView.swift").read_text()
        cls.files = (IOS / "Views/FilesView.swift").read_text()

    def test_muse_remote_file_chip_previews_via_gateway(self):
        self.assertIn("source: .museSession(sid: sid)", self.dsh)
        self.assertIn("FileEntry(name: file.name, path: file.path)",
                      self.dsh)

    def test_history_attachment_chip_previews_via_loader(self):
        self.assertIn("dataLoader: {", self.dsh)
        self.assertIn("api.chatAttachmentData(", self.dsh)
        self.assertIn("downloadLoader: { try await downloadURL() }",
                      self.dsh)

    def test_pane_upload_chip_previews_via_loader(self):
        self.assertIn("client.uploadData(pane: pane, name: name)",
                      self.chat)
        self.assertIn(
            "client.downloadUpload(pane: pane, name: name)",
            self.chat)
        self.assertIn("FilePreviewView(", self.chat)

    def test_no_download_only_chip_labels(self):
        self.assertNotIn("点击下载", self.dsh)
        self.assertNotIn("点击下载", self.chat)
        self.assertIn("点击预览", self.dsh)
        self.assertIn("点击预览", self.chat)

    def test_preview_supports_loader_and_all_kinds(self):
        # Loader-backed attachments reuse the same rendering:
        # markdown rendered/source, html, pdf, video, text.
        self.assertIn("var dataLoader:", self.files)
        self.assertIn("var downloadLoader:", self.files)
        for marker in ("MarkdownView(text: text)",
                       "SandboxedHTMLView(html: html)",
                       "PDFKitView(document: pdfDocument)",
                       "VideoCardView(",
                       "ImageViewerView(image: image)"):
            self.assertIn(marker, self.files)

    def test_single_sheet_per_chip(self):
        # Two .sheet modifiers on one view conflict; chips use
        # one sheet item enum for preview/share.
        self.assertNotIn(".sheet(isPresented: $showPreview)",
                         self.dsh)
        self.assertIn("case preview", self.dsh)
        self.assertIn("case preview", self.chat)

    def test_delivery_markdown_rendered(self):
        self.assertIn('MarkdownView(text: preview.text ?? "")',
                      self.dsh)


if __name__ == "__main__":
    unittest.main()
