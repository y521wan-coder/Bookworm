using System.IO;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media.Imaging;

namespace LanzouAccessibleClient.App;

public partial class SupportWindow : Window
{
    private const string QrPath = @"D:\打赏二维码.jpg";

    public SupportWindow()
    {
        InitializeComponent();
        LoadQr();
    }

    private void LoadQr()
    {
        try
        {
            if (File.Exists(QrPath))
            {
                var bitmap = new BitmapImage();
                bitmap.BeginInit();
                bitmap.CacheOption = BitmapCacheOption.OnLoad;
                bitmap.UriSource = new Uri(QrPath);
                bitmap.EndInit();
                QrImage.Source = bitmap;
            }
            else
            {
                QrMissingText.Visibility = Visibility.Visible;
            }
        }
        catch
        {
            QrMissingText.Visibility = Visibility.Visible;
        }
    }

    private void Window_PreviewKeyDown(object sender, System.Windows.Input.KeyEventArgs e)
    {
        if (e.Key == Key.Escape || (e.Key == Key.Back && Keyboard.Modifiers == ModifierKeys.None))
        {
            e.Handled = true;
            Close();
        }
    }
}
