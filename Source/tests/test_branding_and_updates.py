import builtins
from pathlib import Path

from bookworm import app
from bookworm.config.spec import config_spec
from bookworm.gui.book_viewer.menu_constants import ViewerMenuIds
from bookworm.service.handler import BUILTIN_SERVICES


def test_local_product_name_is_used_in_user_visible_text():
    assert app.display_name == "飞船工具箱"
    assert app.brand_text("About Bookworm") == "About 飞船工具箱"
    assert builtins._("About Bookworm") == "About 飞船工具箱"


def test_application_has_no_online_update_component_or_entry_point():
    service_names = {service.name for service in BUILTIN_SERVICES}
    spec_text = config_spec.getvalue()
    source_root = Path(__file__).resolve().parents[1] / "bookworm"
    resources = source_root / "resources"
    guide_files = [resources / "feichuan_guide.txt", *(resources / "feichuan_guides").glob("*.txt")]
    guide = "\n".join(path.read_text(encoding="utf-8-sig") for path in guide_files)

    assert "otau" not in service_names
    assert "auto_check_for_updates" not in spec_text
    assert "last_update_check" not in spec_text
    assert "changelog" not in ViewerMenuIds.__members__
    assert not hasattr(app, "update_url")
    assert not hasattr(app, "changelog_url")
    assert not (source_root / "update_client.py").exists()
    assert "检查更新" not in guide
