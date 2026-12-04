# coding: utf-8

from io import StringIO

config_spec = StringIO(
    """
[general]
    start_on_login = boolean(default=False)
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
    post_view_mode = option("classic", "list", "full", default="classic")
    show_floor_labels = boolean(default=True)
    read_posts_without_quotes = boolean(default=False)
    list_author_and_content_only = boolean(default=False)
    show_all_thread_posts = boolean(default=False)
    escape_closes = boolean(default=True)
    recent_pages_json = string(default="[]")
    favorites_json = string(default="[]")
    search_history_json = string(default="[]")
[recorder]
    mode = option("mic", "system", "screen_system", "screen_mic", "tab", default="mic")
    device_id = string(default="")
    duration_minutes = integer(default=120, min=1, max=1440)
    folder = string(default="")
[recorder_hotkeys]
    start_mods = integer(default=11)
    start_key = string(default="F1")
    pause_mods = integer(default=11)
    pause_key = string(default="F2")
    resume_mods = integer(default=11)
    resume_key = string(default="F3")
    stop_mods = integer(default=11)
    stop_key = string(default="F4")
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
