using System.IO;

namespace LanzouAccessibleClient.App;

internal static class CrashLog
{
    public static string Path => System.IO.Path.Combine(AppPaths.LogsDirectory, "crash.log");

    public static void Write(Exception exception)
    {
        try
        {
            File.AppendAllText(Path, $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] {exception.GetType().Name}\r\n{exception.StackTrace}\r\n");
        }
        catch
        {
            // Last chance logging must never crash the app.
        }
    }
}
