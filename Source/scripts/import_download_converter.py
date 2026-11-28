"""Import tracked, distributable sources from the standalone downloader."""

import shutil
import subprocess
from pathlib import Path


source = Path(r"D:\FeichuanDownloadConverterDev")
target = Path(__file__).resolve().parents[1] / "download_converter"
prefixes = (
    "src/", "worker/src/", "worker/scripts/", "worker/assets/",
    "worker/licenses/", "worker/tests/", "docs/release/", "third-party/licenses/", "tests/",
)
root_files = {
    "Directory.Build.props", "Directory.Packages.props", "NuGet.Config",
    "global.json", "FeichuanDownloadConverter.slnx", "THIRD_PARTY_NOTICES.txt",
}
tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=source).decode("utf-8")
selected = [name for name in tracked.split("\0") if name.startswith(prefixes) or name in root_files]
for name in selected:
    destination = target / name
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / name, destination)
print(f"Imported {len(selected)} tracked downloader source files")
