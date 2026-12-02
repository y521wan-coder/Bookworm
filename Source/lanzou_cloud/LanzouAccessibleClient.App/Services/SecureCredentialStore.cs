using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace LanzouAccessibleClient.App.Services;

public sealed record SavedCredentials(string Username, string Password);

public sealed class SecureCredentialStore
{
    private readonly string _path = Path.Combine(AppPaths.SettingsDirectory, "lanzou-credentials.bin");

    public void Save(string username, string password)
    {
        var json = JsonSerializer.Serialize(new SavedCredentials(username, password));
        var plain = Encoding.UTF8.GetBytes(json);
        var protectedBytes = ProtectedData.Protect(plain, null, DataProtectionScope.CurrentUser);
        File.WriteAllBytes(_path, protectedBytes);
    }

    public SavedCredentials? Load()
    {
        if (!File.Exists(_path)) return null;

        try
        {
            var protectedBytes = File.ReadAllBytes(_path);
            var plain = ProtectedData.Unprotect(protectedBytes, null, DataProtectionScope.CurrentUser);
            return JsonSerializer.Deserialize<SavedCredentials>(Encoding.UTF8.GetString(plain));
        }
        catch
        {
            return null;
        }
    }
}
