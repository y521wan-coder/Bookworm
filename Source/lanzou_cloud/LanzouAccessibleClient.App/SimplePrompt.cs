using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using Button = System.Windows.Controls.Button;
using HorizontalAlignment = System.Windows.HorizontalAlignment;
using Orientation = System.Windows.Controls.Orientation;
using TextBox = System.Windows.Controls.TextBox;

namespace LanzouAccessibleClient.App;

internal sealed class SimplePrompt : Window
{
    private readonly TextBox _textBox = new();

    public string Response => _textBox.Text;

    public SimplePrompt(string title, string label, string initialValue = "")
    {
        Title = title;
        Width = 420;
        Height = 170;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        ResizeMode = ResizeMode.NoResize;

        var panel = new DockPanel { Margin = new Thickness(12) };
        var labelControl = new TextBlock { Text = label, Margin = new Thickness(0, 0, 0, 8) };
        DockPanel.SetDock(labelControl, Dock.Top);
        panel.Children.Add(labelControl);

        _textBox.Text = initialValue;
        AutomationProperties.SetName(_textBox, label);
        DockPanel.SetDock(_textBox, Dock.Top);
        panel.Children.Add(_textBox);

        var buttons = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Margin = new Thickness(0, 12, 0, 0) };
        var ok = new Button { Content = "确定", MinWidth = 80, IsDefault = true, Margin = new Thickness(0, 0, 8, 0) };
        AutomationProperties.SetName(ok, "确定");
        ok.Click += (_, _) => { DialogResult = true; Close(); };
        var cancel = new Button { Content = "取消", MinWidth = 80, IsCancel = true };
        AutomationProperties.SetName(cancel, "取消");
        buttons.Children.Add(ok);
        buttons.Children.Add(cancel);
        DockPanel.SetDock(buttons, Dock.Bottom);
        panel.Children.Add(buttons);

        Content = panel;
        PreviewKeyDown += (_, e) =>
        {
            if (e.Key == System.Windows.Input.Key.Back &&
                System.Windows.Input.Keyboard.Modifiers == System.Windows.Input.ModifierKeys.None &&
                !(_textBox.IsKeyboardFocusWithin && !_textBox.IsReadOnly))
            {
                e.Handled = true;
                Close();
                return;
            }
            if (ArrowFocusNavigation.KeepOnAction(e))
            {
                e.Handled = true;
            }
        };
        Loaded += (_, _) => _textBox.Focus();
    }
}
