using Application = System.Windows.Application;

namespace LanzouAccessibleClient.App;

public partial class App : Application
{
    protected override void OnStartup(System.Windows.StartupEventArgs e)
    {
        try
        {
            AppPaths.Initialize(Environment.GetEnvironmentVariable("BOOKWORM_LANZOU_DATA"));
        }
        catch (Exception error)
        {
            System.Windows.MessageBox.Show(error.Message, AppInfo.ProductName,
                System.Windows.MessageBoxButton.OK, System.Windows.MessageBoxImage.Error);
            Shutdown(1);
            return;
        }

        base.OnStartup(e);
        DispatcherUnhandledException += (_, args) =>
        {
            CrashLog.Write(args.Exception);
            args.Handled = true;
            System.Windows.MessageBox.Show("程序遇到错误，已写入日志：" + CrashLog.Path, AppInfo.ProductName, System.Windows.MessageBoxButton.OK, System.Windows.MessageBoxImage.Error);
        };
        AppDomain.CurrentDomain.UnhandledException += (_, args) =>
        {
            if (args.ExceptionObject is Exception ex) CrashLog.Write(ex);
        };
        TaskScheduler.UnobservedTaskException += (_, args) =>
        {
            CrashLog.Write(args.Exception);
            args.SetObserved();
        };
    }
}
