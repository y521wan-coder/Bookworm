using LanzouAccessibleClient.App.Models;

namespace LanzouAccessibleClient.App.Services;

public sealed record LanzouShareInfo(string Name, string Url, string Password, string Description);

public interface ILanzouClient
{
    bool IsLoggedIn { get; }
    long CurrentFolderId { get; }
    Task<bool> LoginAsync(string username, string password, CancellationToken cancellationToken);
    Task<bool> LoginWithSavedCookieAsync(CancellationToken cancellationToken);
    Task<IReadOnlyList<LanzouItem>> ListAsync(long folderId, CancellationToken cancellationToken);
    Task<long> CreateFolderAsync(long parentId, string folderName, string description, CancellationToken cancellationToken);
    Task UploadFileAsync(string filePath, long folderId, IProgress<int> progress, CancellationToken cancellationToken);
    Task UploadFolderAsync(string folderPath, long parentId, IProgress<int> progress, IProgress<string> status, CancellationToken cancellationToken);
    Task<LanzouShareInfo> GetShareInfoAsync(LanzouItem item, CancellationToken cancellationToken);
    Task<string> GetDirectDownloadLinkAsync(LanzouItem item, CancellationToken cancellationToken);
    Task DeleteAsync(LanzouItem item, CancellationToken cancellationToken);
    Task RenameAsync(LanzouItem item, string newName, CancellationToken cancellationToken);
    Task SetPasswordAsync(LanzouItem item, string password, CancellationToken cancellationToken);
    Task MoveAsync(LanzouItem item, long targetFolderId, CancellationToken cancellationToken);
    Task MoveItemAsync(LanzouItem item, long targetFolderId, CancellationToken cancellationToken);
    Task CopyItemAsync(LanzouItem item, long targetFolderId, CancellationToken cancellationToken);
    Task DownloadFileAsync(LanzouItem item, string targetDirectory, IProgress<int> progress, CancellationToken cancellationToken);
}
