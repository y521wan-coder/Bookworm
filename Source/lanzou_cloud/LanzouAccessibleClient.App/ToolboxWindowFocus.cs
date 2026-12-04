using System.Runtime.InteropServices;

namespace LanzouAccessibleClient.App;

internal static class ToolboxWindowFocus
{
    [DllImport("user32.dll")]
    private static extern bool IsWindow(IntPtr window);

    [DllImport("user32.dll")]
    private static extern bool ShowWindow(IntPtr window, int command);

    [DllImport("user32.dll")]
    private static extern bool SetForegroundWindow(IntPtr window);

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);

    internal static void ReturnToToolbox()
    {
        if (!long.TryParse(Environment.GetEnvironmentVariable("BOOKWORM_MAIN_WINDOW_HANDLE"), out var value) ||
            !uint.TryParse(Environment.GetEnvironmentVariable("BOOKWORM_MAIN_PROCESS_ID"), out var expectedProcessId))
            return;

        var window = new IntPtr(value);
        if (!IsWindow(window))
            return;
        GetWindowThreadProcessId(window, out var actualProcessId);
        if (actualProcessId != expectedProcessId)
            return;

        ShowWindow(window, 9); // SW_RESTORE
        SetForegroundWindow(window);
    }
}
