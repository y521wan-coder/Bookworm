from bookworm.service.handler import BUILTIN_SERVICES


def test_unused_ocr_and_hidden_feature_services_are_not_started():
    service_names = {service.name for service in BUILTIN_SERVICES}

    assert {"ocr", "ocr_settings", "bookshelf", "url_open", "wikipedia", "webservices"}.isdisjoint(
        service_names
    )
    assert {"text_to_speech", "annotation", "book_sources", "epub_serve"} <= service_names
