# coding: utf-8

from io import StringIO

config_spec = StringIO(
    """
[general]
    language = string(default="default")
    announce_ui_messages = boolean(default=True)
    show_file_name_as_title = boolean(default=False)
    open_with_last_position = boolean(default=True)
    play_pagination_sound = boolean(default=True)
    include_page_label = boolean(default=False)
    show_reading_progress_percentage = boolean(default=True)
    use_continuous_reading = boolean(default=True)
[history]
    recent_terms = list(default=list())
    last_folder = string(default="")
    book_download_folder = string(default="")
    set_file_assoc = integer(default=0)
[zdsr_forum]
    post_view_mode = option("classic", "list", default="classic")
    escape_closes = boolean(default=True)
    recent_pages_json = string(default="[]")
    favorites_json = string(default="[]")
    search_history_json = string(default="[]")
[appearance]
    apply_text_styles = boolean(default=True)
    start_maximized = boolean(default=False)
    show_application_toolbar = boolean(default=True)
    use_opendyslexic_font = boolean(default=False)
    font_facename = string(default="")
    font_family = string(default="")
    font_point_size = integer(default=12)
    use_bold_font = boolean(default=False)
    text_view_margins = integer(default=10, min=0, max=100)
    text_wrap = boolean(default=False)
[advanced]
"""
)
