using System.Text.RegularExpressions;

namespace AccessibleVideoToText.Infrastructure;

public sealed record PendingDownloadResume(
    string Input,
    int ProcessingMode,
    string QualityPreference,
    bool InteractiveDouyinLogin,
    string DouyinNoteContent,
    string? BatchChoice = null,
    string? PlaylistMode = null,
    int SchemaVersion = 1,
    DateTimeOffset? UpdatedAtUtc = null);

public sealed partial class DownloadResumeStore
{
    private static readonly HashSet<string> SensitiveQueryNames = new(StringComparer.OrdinalIgnoreCase)
    {
        "access_token", "auth", "authorization", "credential", "expires", "key",
        "policy", "signature", "sign", "sig", "token", "x-amz-credential",
        "x-amz-security-token", "x-amz-signature", "x-cos-security-token"
    };

    private readonly LocalDataPaths paths;

    public DownloadResumeStore(LocalDataPaths paths)
    {
        this.paths = paths ?? throw new ArgumentNullException(nameof(paths));
        paths.EnsureDirectories();
    }

    public async Task<PendingDownloadResume?> LoadAsync(CancellationToken cancellationToken)
    {
        var value = await AtomicPrivateJson.ReadAsync<PendingDownloadResume>(
            paths.DownloadResumeFile,
            cancellationToken).ConfigureAwait(false);
        if (value is null || value.SchemaVersion != 1 || !CanPersistInput(value.Input))
        {
            return null;
        }

        return Normalize(value);
    }

    public async Task<bool> TrySaveAsync(
        PendingDownloadResume value,
        CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(value);
        if (!CanPersistInput(value.Input))
        {
            await ClearAsync(cancellationToken).ConfigureAwait(false);
            return false;
        }

        await AtomicPrivateJson.WriteAsync(
            paths.DownloadResumeFile,
            Normalize(value) with { UpdatedAtUtc = DateTimeOffset.UtcNow },
            cancellationToken).ConfigureAwait(false);
        return true;
    }

    public Task ClearAsync(CancellationToken cancellationToken)
    {
        cancellationToken.ThrowIfCancellationRequested();
        try
        {
            File.Delete(paths.DownloadResumeFile);
        }
        catch (DirectoryNotFoundException)
        {
        }
        return Task.CompletedTask;
    }

    public static bool CanPersistInput(string? input)
    {
        var text = input?.Trim();
        if (string.IsNullOrWhiteSpace(text) || text.Length > 16_384)
        {
            return false;
        }

        foreach (Match match in HttpUrlRegex().Matches(text))
        {
            if (!Uri.TryCreate(match.Value, UriKind.Absolute, out var uri))
            {
                return false;
            }

            var query = uri.Query.TrimStart('?');
            foreach (var pair in query.Split('&', StringSplitOptions.RemoveEmptyEntries))
            {
                var name = Uri.UnescapeDataString(pair.Split('=', 2)[0]).Trim();
                if (SensitiveQueryNames.Contains(name) ||
                    name.Contains("token", StringComparison.OrdinalIgnoreCase) ||
                    name.Contains("signature", StringComparison.OrdinalIgnoreCase))
                {
                    return false;
                }
            }
        }

        return HttpUrlRegex().IsMatch(text);
    }

    private static PendingDownloadResume Normalize(PendingDownloadResume value)
    {
        var mode = value.ProcessingMode is >= 0 and <= 2 ? value.ProcessingMode : 0;
        var quality = string.IsNullOrWhiteSpace(value.QualityPreference)
            ? "best"
            : value.QualityPreference.Trim();
        var note = value.DouyinNoteContent == "images_and_audio"
            ? "images_and_audio"
            : "audio_only";
        var batchChoice = string.IsNullOrWhiteSpace(value.BatchChoice)
            ? null
            : value.BatchChoice.Trim();
        var playlistMode = value.PlaylistMode is "single" or "all"
            ? value.PlaylistMode
            : null;
        return value with
        {
            Input = value.Input.Trim(),
            ProcessingMode = mode,
            QualityPreference = quality,
            DouyinNoteContent = note,
            BatchChoice = batchChoice,
            PlaylistMode = playlistMode,
            SchemaVersion = 1
        };
    }

    [GeneratedRegex("""https?://[^\s\]\)>'"]+""", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant)]
    private static partial Regex HttpUrlRegex();
}
