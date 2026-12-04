using AccessibleVideoToText.App;
using Microsoft.VisualStudio.TestTools.UnitTesting;

namespace AccessibleVideoToText.Tests;

[TestClass]
public class ArrowFocusTests
{
    [TestMethod]
    public void ArrowKeysStayOnButtonsWhileTabAndSelectorArrowsRemainNative()
    {
        using var button = new Button();
        using var checkBox = new CheckBox();
        using var listBox = new ListBox();
        using var comboBox = new ComboBox();
        using var radioButton = new RadioButton();

        foreach (var key in new[] { Keys.Up, Keys.Down, Keys.Left, Keys.Right })
        {
            Assert.IsTrue(ArrowFocusForm.KeepsFocusOnAction(key, button));
            Assert.IsTrue(ArrowFocusForm.KeepsFocusOnAction(key, checkBox));
            Assert.IsFalse(ArrowFocusForm.KeepsFocusOnAction(key, listBox));
            Assert.IsFalse(ArrowFocusForm.KeepsFocusOnAction(key, comboBox));
            Assert.IsFalse(ArrowFocusForm.KeepsFocusOnAction(key, radioButton));
        }

        Assert.IsFalse(ArrowFocusForm.KeepsFocusOnAction(Keys.Tab, button));
        Assert.IsFalse(ArrowFocusForm.KeepsFocusOnAction(Keys.Control | Keys.Up, button));
    }
}
