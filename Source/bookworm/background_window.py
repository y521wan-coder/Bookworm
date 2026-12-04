"""Share the main toolbox tray icon with long-running feature windows."""


def toolbox_window(window):
    current = window
    while current is not None:
        if hasattr(current, "background_window") and hasattr(current, "hide_to_tray"):
            return current
        current = current.GetParent() if hasattr(current, "GetParent") else None
    return None


def is_alive(window):
    try:
        return window is not None and bool(window) and not window.IsBeingDeleted()
    except RuntimeError:
        return False


def hide_to_tray(window, event=None):
    """Hide a feature and keep its work alive; return False if no tray is available."""
    owner = toolbox_window(window)
    if owner is None or not owner.background_window(window):
        return False
    if event is not None and event.CanVeto():
        event.Veto()
    return True


def forget(window):
    owner = toolbox_window(window)
    if owner is not None and hasattr(owner, "forget_background_window"):
        owner.forget_background_window(window)
