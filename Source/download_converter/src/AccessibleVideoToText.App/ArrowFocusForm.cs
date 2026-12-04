namespace AccessibleVideoToText.App;

/// <summary>Reserve Tab for moving between controls; arrows stay within lists and selectors.</summary>
public class ArrowFocusForm : Form
{
    protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
    {
        if (keyData == Keys.Back && !IsEditableInput(FocusedChild()))
        {
            Close();
            return true;
        }
        return base.ProcessCmdKey(ref msg, keyData);
    }

    protected static bool IsEditableInput(Control? focused) =>
        focused is TextBoxBase { ReadOnly: false } or
        ComboBox { DropDownStyle: ComboBoxStyle.DropDown } or
        UpDownBase;

    protected override bool ProcessDialogKey(Keys keyData)
    {
        if (KeepsFocusOnAction(keyData, FocusedChild()))
        {
            return true;
        }

        return base.ProcessDialogKey(keyData);
    }

    public static bool KeepsFocusOnAction(Keys keyData, Control? focused)
    {
        var key = keyData & Keys.KeyCode;
        return (keyData & Keys.Modifiers) == Keys.None
            && key is Keys.Up or Keys.Down or Keys.Left or Keys.Right
            && focused is ButtonBase and not RadioButton;
    }

    protected Control? FocusedChild()
    {
        Control parent = this;
        while (true)
        {
            Control? next = null;
            foreach (Control child in parent.Controls)
            {
                if (child.ContainsFocus)
                {
                    next = child;
                    break;
                }
            }

            if (next is null)
            {
                return parent == this ? null : parent;
            }

            parent = next;
        }
    }
}
