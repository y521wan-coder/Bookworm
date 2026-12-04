"""Check distribution boundaries without importing the executable PyInstaller spec."""

import ast
from pathlib import Path


def test_component_payload_keeps_dependencies_and_excludes_runtime_data(tmp_path):
    spec = Path(__file__).parents[1] / "scripts" / "builder" / "Bookworm.spec"
    tree = ast.parse(spec.read_text(encoding="utf-8"))
    function = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name == "component_data")
    namespace = {"Path": Path}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(spec), "exec"), namespace)
    retained = ["tool.exe", "tool.dll", "tool.runtimeconfig.json", "tools/ffmpeg.exe",
                "assets/complete.wav", "zh-Hans/tool.resources.dll", "ZDSRAPI.ini"]
    excluded = ["logs/session.txt", "Logs/nested/session.json", "settings/account.json",
                "user-config/preferences.ini", ".appdata/cookies.txt", "trace.log",
                "book_favorites.sqlite3", "private.key", "private.pem"]
    for name in retained + excluded:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
    payload = namespace["component_data"](tmp_path, "component")
    assert {Path(src).relative_to(tmp_path).as_posix() for src, _ in payload} == set(retained)
    for src, destination in payload:
        assert Path(destination) == Path("component") / Path(src).relative_to(tmp_path).parent
    # Filtering must never remove the original user's runtime files.
    assert all((tmp_path / name).exists() for name in excluded)
