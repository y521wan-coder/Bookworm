using System.Windows.Input;

namespace LanzouAccessibleClient.App;

internal static class ArrowFocusNavigation
{
    public static bool KeepOnAction(System.Windows.Input.KeyEventArgs e) =>
        Keyboard.Modifiers == ModifierKeys.None
        && e.Key is Key.Up or Key.Down or Key.Left or Key.Right
        && (Keyboard.FocusedElement is System.Windows.Controls.Primitives.ButtonBase
            and not System.Windows.Controls.RadioButton
            and not System.Windows.Controls.Primitives.RepeatButton
            or System.Windows.Controls.Expander);
}
