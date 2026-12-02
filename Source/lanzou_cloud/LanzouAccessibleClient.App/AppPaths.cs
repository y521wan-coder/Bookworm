using System.IO;

namespace LanzouAccessibleClient.App;

internal static class AppPaths
{
    public static string DataRoot { get; private set; } = null!;
    public static string LogsDirectory => Path.Combine(DataRoot, "logs");
    public static string SettingsDirectory => Path.Combine(DataRoot, "settings");

    public static void Initialize(string? root)
    {
        if (string.IsNullOrWhiteSpace(root) || !Path.IsPathFullyQualified(root))
        {
            throw new ArgumentException("请从飞船工具箱首页打开蓝奏云。");
        }

        DataRoot = Path.GetFullPath(root);
        Directory.CreateDirectory(LogsDirectory);
        Directory.CreateDirectory(SettingsDirectory);
    }
}
