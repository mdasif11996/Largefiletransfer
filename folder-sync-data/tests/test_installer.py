import tempfile
import unittest
from pathlib import Path

from install import PAYLOAD_FILES, copy_payload


class InstallerPayloadTests(unittest.TestCase):
    def test_copies_bundled_applications_and_assets(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "payload"
            destination = root / "installed"
            (source / "assets").mkdir(parents=True)
            for name in PAYLOAD_FILES:
                (source / name).write_text(name, encoding="utf-8")
            (source / "assets" / "logo.svg").write_text(
                "<svg />", encoding="utf-8")

            copy_payload(source, destination)

            for name in PAYLOAD_FILES:
                self.assertEqual(
                    (destination / name).read_text(encoding="utf-8"), name)
            self.assertTrue((destination / "assets" / "logo.svg").is_file())

    def test_missing_payload_fails_before_creating_install_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "payload"
            destination = root / "installed"
            source.mkdir()

            with self.assertRaisesRegex(FileNotFoundError, "FolderSyncTool.exe"):
                copy_payload(source, destination)

            self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
