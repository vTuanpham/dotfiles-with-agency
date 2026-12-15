import base64
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


loader = SourceFileLoader("file_opener", str(Path(__file__).resolve().parents[1] / "shell/.local/bin/open"))
opener = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(opener)


class FileOpenerTests(unittest.TestCase):
    def test_wsl_routes_known_file_types_and_folders_to_windows(self):
        with (tempfile.TemporaryDirectory() as tmp,
              patch.dict(os.environ, {"WSL_DISTRO_NAME": "Ubuntu"}),
              patch.object(opener.shutil, "which", side_effect=lambda cmd: "/bin/" + cmd),
              patch.object(opener, "open_windows") as windows,
              patch.object(opener, "open_desktop") as desktop,
              patch.object(opener.sys.stdin, "isatty", return_value=False)):
            folder = Path(tmp)
            for name in ("photo.PNG", "song.mp3", "clip.mkv", "report.pdf", "sheet.xlsx", "backup.tar.gz"):
                path = folder / name
                path.touch()
                self.assertEqual(opener.open_target(path.as_uri()), 0)
                windows.assert_called_with(path, "/bin/powershell.exe")
            self.assertEqual(opener.open_target(str(folder)), 0)
            windows.assert_called_with(folder, "/bin/powershell.exe")
            for name in ("screenshot.png.exe", "script.ps1", "page.html"):
                path = folder / name
                path.touch()
                self.assertEqual(opener.open_target(str(path)), 0)
                desktop.assert_called_with(str(path))
            for url in ("https://example.com/", "claude-cli://example"):
                self.assertEqual(opener.open_target(url), 0)
                desktop.assert_called_with(url)
            self.assertEqual(windows.call_count, 7)

    def test_windows_launch_preserves_literal_filename(self):
        path = Path("/tmp/Name's $photo & ảnh.png")
        converted = "C:\\Media\\Name's $photo & ảnh.png"
        with (patch.object(opener.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, converted + "\n")) as run,
              patch.object(opener, "launch") as launch):
            opener.open_windows(path, "powershell.exe")
        self.assertEqual(run.call_args.args[0], ["wslpath", "-w", str(path)])
        script = base64.b64decode(launch.call_args.args[0][-1]).decode("utf-16-le")
        self.assertEqual(script, "Start-Process -ErrorAction Stop -FilePath 'C:\\Media\\Name''s $photo & ảnh.png'")

    def test_linux_uses_the_desktop_and_interactive_text_uses_the_editor(self):
        with (tempfile.TemporaryDirectory() as tmp,
              patch.dict(os.environ, {"EDITOR": "vi -R"}, clear=True),
              patch.object(opener.shutil, "which", return_value="installed"),
              patch.object(opener, "launch") as launch,
              patch.object(opener.sys.stdin, "isatty", return_value=False) as tty,
              patch.object(opener.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "application/json\n")) as run):
            path = Path(tmp) / "document.json"
            path.touch()
            self.assertEqual(opener.open_target(str(path)), 0)
            launch.assert_called_once_with(["gio", "open", str(path)])
            tty.return_value = True
            self.assertEqual(opener.open_target(str(path)), 0)
            self.assertEqual(run.call_args.args[0], ["vi", "-R", str(path)])

    def test_launch_reports_one_error_and_discards_success_chatter(self):
        opener.launch([sys.executable, "-c", "print('launcher chatter')"])
        with self.assertRaisesRegex(RuntimeError, r"^no default app$"):
            opener.launch([sys.executable, "-c", "print('probing\\nno default app'); exit(1)"])


if __name__ == "__main__":
    unittest.main()
