using System.IO;
using System.Security.Cryptography;
using System.Text;

namespace LanzouAccessibleClient.App.Services;

public sealed class SecureCookieStore
{
    private readonly string _path = Path.Combine(AppPaths.SettingsDirectory, "lanzou-cookie.bin");

    public void Save(string cookieHeader)
    {
        var plain = Encoding.UTF8.GetBytes(cookieHeader);
        var protectedBytes = ProtectedData.Protect(plain, null, DataProtectionScope.CurrentUser);
        File.WriteAllBytes(_path, protectedBytes);
    }

    public string? Load()
    {
        if (!File.Exists(_path)) return null;

        try
        {
            var protectedBytes = File.ReadAllBytes(_path);
            var plain = ProtectedData.Unprotect(protectedBytes, null, DataProtectionScope.CurrentUser);
            return Encoding.UTF8.GetString(plain);
        }
        catch
        {
            return null;
        }
    }
}
