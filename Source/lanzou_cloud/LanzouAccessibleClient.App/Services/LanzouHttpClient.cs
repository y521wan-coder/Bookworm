using System.IO;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using LanzouAccessibleClient.App.Models;

namespace LanzouAccessibleClient.App.Services;

public sealed class LanzouHttpClient : ILanzouClient, IDisposable
{
    private static readonly Uri BaseUri = new("https://pc.woozooo.com/");
    private static readonly Uri AccountsBaseUri = new("https://accounts.woozooo.com/");
    private const string AcwKey = "3000176000856006061501533003690027800375";
    private const long MaxUploadBytes = 100L * 1024 * 1024;
    private readonly CookieContainer _cookies = new();
    private readonly HttpClient _http;
    private readonly SecureCookieStore _cookieStore = new();
    private long _uid;

    private sealed record DownloadEntry(LanzouItem Item, string TargetDirectory);

    public bool IsLoggedIn { get; private set; }
    public long CurrentFolderId { get; private set; } = -1;

    public LanzouHttpClient()
    {
        var handler = new HttpClientHandler
        {
            CookieContainer = _cookies,
            AutomaticDecompression = DecompressionMethods.All
        };
        _http = new HttpClient(handler)
        {
            BaseAddress = BaseUri,
            Timeout = TimeSpan.FromSeconds(45)
        };
        _http.DefaultRequestHeaders.UserAgent.ParseAdd("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36");
        _http.DefaultRequestHeaders.Referrer = new Uri("https://pc.woozooo.com/mydisk.php");
        _http.DefaultRequestHeaders.AcceptLanguage.ParseAdd("zh-CN,zh;q=0.9");
    }

    public async Task<bool> LoginWithSavedCookieAsync(CancellationToken cancellationToken)
    {
        var header = _cookieStore.Load();
        if (string.IsNullOrWhiteSpace(header)) return false;

        ApplyCookieHeader(header);
        _uid = ReadUidFromCookies();

        try
        {
            using var response = await PostJsonAsync("doupload.php", new()
            {
                ["task"] = "5",
                ["folder_id"] = "-1",
                ["pg"] = "1"
            }, cancellationToken);

            IsLoggedIn = IsSuccess(response);
            return IsLoggedIn;
        }
        catch
        {
            IsLoggedIn = false;
            return false;
        }
    }

    public async Task<bool> LoginAsync(string username, string password, CancellationToken cancellationToken)
    {
        await EnsureAccountsChallengeCookieAsync(cancellationToken);

        using var request = new HttpRequestMessage(HttpMethod.Post, new Uri(AccountsBaseUri, "accounts.php"));
        request.Headers.Referrer = new Uri("https://accounts.woozooo.com/accounts.php?action=login&ref=pc.woozooo.com");
        request.Headers.Add("X-Requested-With", "XMLHttpRequest");
        request.Content = new FormUrlEncodedContent(new Dictionary<string, string>
        {
            ["task"] = "uselogin",
            ["username"] = username,
            ["password"] = password,
            ["ref"] = "pc.woozooo.com"
        });

        using var response = await _http.SendAsync(request, cancellationToken);
        var text = await response.Content.ReadAsStringAsync(cancellationToken);
        using var json = JsonDocument.Parse(text);
        if (!IsSuccess(json))
        {
            var message = json.RootElement.TryGetProperty("msgs", out var msgs) ? msgs.ToString() : "请确认账号密码正确，或稍后再试。";
            throw new InvalidOperationException("登录失败：" + message);
        }

        var redirectUrl = json.RootElement.TryGetProperty("msgs", out var redirectElement) ? redirectElement.ToString() : "";
        if (string.IsNullOrWhiteSpace(redirectUrl))
        {
            throw new InvalidOperationException("登录成功但未收到蓝奏云跳转地址。");
        }

        await _http.GetAsync(redirectUrl, cancellationToken);
        var myDisk = await _http.GetStringAsync("mydisk.php", cancellationToken);
        if (myDisk.Contains("网盘用户登录", StringComparison.Ordinal) || myDisk.Contains("accounts.php?action=login", StringComparison.Ordinal))
        {
            throw new InvalidOperationException("登录跳转完成后仍未取得网盘登录状态，请稍后再试。");
        }

        _uid = ReadUidFromCookies();
        IsLoggedIn = true;
        _cookieStore.Save(_cookies.GetCookieHeader(BaseUri));
        return true;
    }

    public async Task<IReadOnlyList<LanzouItem>> ListAsync(long folderId, CancellationToken cancellationToken)
    {
        return await ListCoreAsync(folderId, true, cancellationToken);
    }

    private async Task<IReadOnlyList<LanzouItem>> ListCoreAsync(long folderId, bool updateCurrentFolder, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        if (updateCurrentFolder)
        {
            CurrentFolderId = folderId;
        }

        var result = new List<LanzouItem>();
        var foldersResponse = await PostJsonAsync("doupload.php" + (_uid > 0 ? $"?uid={_uid}" : ""), new()
        {
            ["task"] = "47",
            ["folder_id"] = folderId.ToString()
        }, cancellationToken);

        if (foldersResponse.RootElement.TryGetProperty("text", out var folders) && folders.ValueKind == JsonValueKind.Array)
        {
            foreach (var folder in folders.EnumerateArray())
            {
                result.Add(new LanzouItem
                {
                    Id = ReadLong(folder, "fol_id"),
                    Name = ReadString(folder, "name"),
                    IsFolder = true,
                    HasPassword = ReadString(folder, "onof") == "1",
                    HasDescription = !string.IsNullOrWhiteSpace(ReadString(folder, "folder_des"))
                });
            }
        }

        var page = 1;
        while (true)
        {
            var filesResponse = await PostJsonAsync("doupload.php", new()
            {
                ["task"] = "5",
                ["folder_id"] = folderId.ToString(),
                ["pg"] = page.ToString()
            }, cancellationToken);

            var info = filesResponse.RootElement.TryGetProperty("info", out var infoElement) ? infoElement.ToString() : "0";
            if (info == "0") break;

            if (filesResponse.RootElement.TryGetProperty("text", out var files) && files.ValueKind == JsonValueKind.Array)
            {
                foreach (var file in files.EnumerateArray())
                {
                    result.Add(new LanzouItem
                    {
                        Id = ReadLong(file, "id"),
                        Name = WebUtility.HtmlDecode(ReadString(file, "name_all")),
                        IsFolder = false,
                        Size = ReadString(file, "size").Replace(",", ""),
                        Time = ReadString(file, "time"),
                        HasPassword = ReadString(file, "onof") == "1",
                        HasDescription = ReadString(file, "is_des") == "1"
                    });
                }
            }

            page++;
            if (page > 200) break;
        }

        return result.OrderByDescending(x => x.IsFolder).ThenBy(x => x.Name, StringComparer.CurrentCultureIgnoreCase).ToList();
    }

    public async Task<long> CreateFolderAsync(long parentId, string folderName, string description, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        var safeName = folderName.Replace(' ', '_');
        var response = await PostJsonAsync("doupload.php", new()
        {
            ["task"] = "2",
            ["parent_id"] = parentId.ToString(),
            ["folder_name"] = safeName,
            ["folder_description"] = description
        }, cancellationToken);

        if (!IsSuccess(response)) throw new InvalidOperationException("创建文件夹失败。");
        var folders = await ListAsync(parentId, cancellationToken);
        return folders.FirstOrDefault(x => x.IsFolder && string.Equals(x.Name, safeName, StringComparison.CurrentCultureIgnoreCase))?.Id ?? -1;
    }

    public async Task UploadFileAsync(string filePath, long folderId, IProgress<int> progress, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        progress.Report(0);
        var fileName = Path.GetFileName(filePath);
        using var form = new BrowserMultipartUploadContent(filePath, fileName, new Dictionary<string, string>
        {
            ["task"] = "1",
            ["vie"] = "2",
            ["ve"] = "2",
            ["folder_id"] = folderId.ToString(),
            ["folder_id_bb_n"] = folderId.ToString(),
            ["folder_id_bibao"] = folderId.ToString(),
            ["name"] = fileName
        }, progress);

        using var request = new HttpRequestMessage(HttpMethod.Post, "html5up.php");
        request.Headers.Referrer = new Uri("https://pc.woozooo.com/mydisk.php?item=files&action=index");
        request.Content = form;
        using var response = await _http.SendAsync(request, cancellationToken);
        var text = await response.Content.ReadAsStringAsync(cancellationToken);

        if (text.TrimStart().StartsWith("<", StringComparison.Ordinal))
        {
            // 返回了网页而不是 JSON：通常是登录失效被跳转到登录页，触发自动重新登录
            IsLoggedIn = false;
            throw new SessionExpiredException();
        }

        using var json = JsonDocument.Parse(text);
        if (IsLoginRequired(json))
        {
            IsLoggedIn = false;
            throw new SessionExpiredException();
        }

        if (!IsSuccess(json))
        {
            var message = ReadString(json.RootElement, "info");
            throw new InvalidOperationException("上传失败：" + (string.IsNullOrWhiteSpace(message) ? text : message));
        }
        progress.Report(100);
    }

    public async Task UploadFolderAsync(string folderPath, long parentId, IProgress<int> progress, IProgress<string> status, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        progress.Report(0);
        var totalSteps = CountLocalFolderUploadSteps(folderPath);
        var completedSteps = 0;
        var rootName = Path.GetFileName(folderPath.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar));
        status.Report("创建文件夹：" + rootName);
        var rootId = await CreateFolderAsync(parentId, rootName, "", cancellationToken);
        if (rootId < 0) throw new InvalidOperationException("创建远程根文件夹失败。");
        ReportStepProgress(progress, ++completedSteps, totalSteps);
        await UploadFolderContentsAsync(folderPath, rootId, progress, status, totalSteps, () => completedSteps, value => completedSteps = value, cancellationToken);
        progress.Report(100);
    }

    public async Task<LanzouShareInfo> GetShareInfoAsync(LanzouItem item, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        var task = item.IsFolder ? "18" : "22";
        var idName = item.IsFolder ? "folder_id" : "file_id";
        var response = await PostJsonAsync("doupload.php", new()
        {
            ["task"] = task,
            [idName] = item.Id.ToString()
        }, cancellationToken);

        if (!IsSuccess(response))
        {
            var message = ReadString(response.RootElement, "info");
            throw new InvalidOperationException(string.IsNullOrWhiteSpace(message) ? "蓝奏云没有返回分享信息。" : message);
        }

        if (!response.RootElement.TryGetProperty("info", out var info) || info.ValueKind != JsonValueKind.Object)
        {
            throw new InvalidOperationException("蓝奏云分享接口返回格式异常。");
        }

        if (item.IsFolder)
        {
            var folderUrl = ReadString(info, "new_url");
            if (string.IsNullOrWhiteSpace(folderUrl))
            {
                throw new InvalidOperationException("蓝奏云没有返回文件夹分享链接。");
            }

            return new LanzouShareInfo(
                ReadString(info, "name"),
                folderUrl,
                ReadString(info, "onof") == "1" ? ReadString(info, "pwd") : "",
                ReadString(info, "des"));
        }

        var domain = ReadString(info, "is_newd").TrimEnd('/');
        var fileCode = ReadString(info, "f_id").TrimStart('/');
        if (string.IsNullOrWhiteSpace(domain) || string.IsNullOrWhiteSpace(fileCode))
        {
            throw new InvalidOperationException("蓝奏云没有返回文件分享链接。");
        }

        var url = domain + "/" + fileCode;
        return new LanzouShareInfo(item.Name, url, ReadString(info, "onof") == "1" ? ReadString(info, "pwd") : "", "");
    }

    public async Task<string> GetDirectDownloadLinkAsync(LanzouItem item, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        if (item.IsFolder) throw new NotSupportedException("文件夹没有单个下载直连。");

        var share = await GetShareInfoAsync(item, cancellationToken);
        var shareUri = new Uri(share.Url);
        var downloadHtml = await GetSharePageAsync(shareUri, cancellationToken);

        var fileId = Regex.Match(downloadHtml, @"ajaxm\.php\?file=(?<id>\d+)").Groups["id"].Value;
        if (string.IsNullOrWhiteSpace(fileId))
        {
            var iframeSrc = Regex.Match(downloadHtml, @"<iframe[^>]+src\s*=\s*['""](?<src>[^'""]+)['""]").Groups["src"].Value;
            if (!string.IsNullOrWhiteSpace(iframeSrc))
            {
                var iframeUri = new Uri(shareUri, iframeSrc);
                var iframeHtml = await GetSharePageAsync(iframeUri, cancellationToken);
                fileId = Regex.Match(iframeHtml, @"ajaxm\.php\?file=(?<id>\d+)").Groups["id"].Value;
                if (!string.IsNullOrWhiteSpace(fileId))
                {
                    downloadHtml = iframeHtml;
                }
            }
        }

        if (string.IsNullOrWhiteSpace(fileId))
        {
            throw new InvalidOperationException("没有在分享页找到下载接口参数。");
        }

        var signs = ExtractDownloadSigns(downloadHtml);
        if (signs.Count == 0)
        {
            throw new InvalidOperationException("没有在分享页找到下载签名。");
        }

        foreach (var sign in signs)
        {
            var direct = await TryResolveDirectLinkAsync(shareUri, fileId, sign, share.Password, downloadHtml, cancellationToken);
            if (!string.IsNullOrWhiteSpace(direct))
            {
                return direct;
            }
        }

        throw new InvalidOperationException("蓝奏云没有返回可用下载直连，可能是提取码已变更或直连接口规则变化。");
    }

    private static List<string> ExtractDownloadSigns(string html)
    {
        var signs = new List<string>();

        signs.AddRange(Regex.Matches(html, @"['""]sign['""]\s*:\s*['""](?<sign>[^'""]+)['""]")
            .Select(x => x.Groups["sign"].Value));

        signs.AddRange(Regex.Matches(html, @"wp_sign\s*=\s*'(?<sign>[^']+)'")
            .Select(x => x.Groups["sign"].Value));

        signs.AddRange(Regex.Matches(html, @"v3c\s*=\s*'(?<sign>[^']+)'")
            .Select(x => x.Groups["sign"].Value));

        signs.AddRange(Regex.Matches(html, @"sign=(?<sign>[A-Za-z0-9_\-]+)&")
            .Select(x => x.Groups["sign"].Value));

        foreach (Match m in Regex.Matches(html, @"['""]sign['""]\s*:\s*(?<var>[A-Za-z_][A-Za-z0-9_]*)&"))
        {
            var varName = m.Groups["var"].Value;
            var varValue = Regex.Match(html, $"var\\s+{Regex.Escape(varName)}\\s*=\\s*'(?<v>[^']+)'").Groups["v"].Value;
            if (!string.IsNullOrWhiteSpace(varValue))
            {
                signs.Add(varValue);
            }
        }

        return signs
            .Where(x => !string.IsNullOrWhiteSpace(x) && x != "<1>")
            .Distinct()
            .ToList();
    }

    public async Task DeleteAsync(LanzouItem item, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        if (item.IsFolder)
        {
            await DeleteFolderRecursiveAsync(item.Id, cancellationToken);
        }
        else
        {
            var response = await PostJsonAsync("doupload.php", new Dictionary<string, string> { ["task"] = "6", ["file_id"] = item.Id.ToString() }, cancellationToken);
            if (!IsSuccess(response)) throw new InvalidOperationException("删除失败。");
        }
    }

    private async Task DeleteFolderRecursiveAsync(long folderId, CancellationToken cancellationToken)
    {
        var children = await ListCoreAsync(folderId, false, cancellationToken);
        foreach (var child in children)
        {
            cancellationToken.ThrowIfCancellationRequested();
            if (child.IsFolder)
            {
                await DeleteFolderRecursiveAsync(child.Id, cancellationToken);
            }
            else
            {
                var response = await PostJsonAsync("doupload.php", new Dictionary<string, string> { ["task"] = "6", ["file_id"] = child.Id.ToString() }, cancellationToken);
                if (!IsSuccess(response)) throw new InvalidOperationException("删除失败。");
            }
        }

        var del = await PostJsonAsync("doupload.php", new Dictionary<string, string> { ["task"] = "3", ["folder_id"] = folderId.ToString() }, cancellationToken);
        if (!IsSuccess(del)) throw new InvalidOperationException("删除失败。");
    }

    public async Task RenameAsync(LanzouItem item, string newName, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        var response = await PostJsonAsync("doupload.php", item.IsFolder
            ? new Dictionary<string, string> { ["task"] = "4", ["folder_id"] = item.Id.ToString(), ["folder_name"] = newName, ["folder_description"] = "" }
            : new Dictionary<string, string> { ["task"] = "46", ["file_id"] = item.Id.ToString(), ["file_name"] = newName, ["type"] = "2" }, cancellationToken);

        if (!IsSuccess(response)) throw new InvalidOperationException(item.IsFolder ? "重命名文件夹失败。" : "重命名文件失败；蓝奏云可能要求会员权限。");
    }

    public async Task SetPasswordAsync(LanzouItem item, string password, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        var response = await PostJsonAsync("doupload.php", item.IsFolder
            ? new Dictionary<string, string> { ["task"] = "16", ["folder_id"] = item.Id.ToString(), ["shows"] = string.IsNullOrEmpty(password) ? "0" : "1", ["shownames"] = password }
            : new Dictionary<string, string> { ["task"] = "23", ["file_id"] = item.Id.ToString(), ["shows"] = string.IsNullOrEmpty(password) ? "0" : "1", ["shownames"] = password }, cancellationToken);

        if (!IsSuccess(response)) throw new InvalidOperationException("设置提取码失败。");
    }

    public async Task MoveAsync(LanzouItem item, long targetFolderId, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        if (item.IsFolder) throw new NotSupportedException("文件夹移动需要递归复制，当前版本先支持文件移动。");
        var response = await PostJsonAsync("doupload.php", new()
        {
            ["task"] = "20",
            ["file_id"] = item.Id.ToString(),
            ["folder_id"] = targetFolderId.ToString()
        }, cancellationToken);

        if (!IsSuccess(response)) throw new InvalidOperationException("移动失败。");
    }
    public async Task MoveItemAsync(LanzouItem item, long targetFolderId, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        if (item.IsFolder)
        {
            await MoveFolderAsync(item, targetFolderId, cancellationToken);
        }
        else
        {
            await MoveAsync(item, targetFolderId, cancellationToken);
        }
    }

    private async Task MoveFolderAsync(LanzouItem folder, long targetFolderId, CancellationToken cancellationToken)
    {
        var newFolderId = await CreateFolderAsync(targetFolderId, folder.Name, "", cancellationToken);
        if (newFolderId < 0) throw new InvalidOperationException("移动文件夹：创建目标文件夹失败。");
        var children = await ListCoreAsync(folder.Id, false, cancellationToken);
        foreach (var child in children)
        {
            cancellationToken.ThrowIfCancellationRequested();
            if (child.IsFolder)
            {
                await MoveFolderAsync(child, newFolderId, cancellationToken);
            }
            else
            {
                await MoveAsync(child, newFolderId, cancellationToken);
            }
        }

        await DeleteAsync(folder, cancellationToken);
    }

    public async Task CopyItemAsync(LanzouItem item, long targetFolderId, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        if (item.IsFolder)
        {
            await CopyFolderAsync(item, targetFolderId, cancellationToken);
        }
        else
        {
            await CopyFileAsync(item, targetFolderId, cancellationToken);
        }
    }

    private async Task CopyFolderAsync(LanzouItem folder, long targetFolderId, CancellationToken cancellationToken)
    {
        var newFolderId = await CreateFolderAsync(targetFolderId, folder.Name, "", cancellationToken);
        if (newFolderId < 0) throw new InvalidOperationException("复制文件夹：创建目标文件夹失败。");
        var children = await ListCoreAsync(folder.Id, false, cancellationToken);
        foreach (var child in children)
        {
            cancellationToken.ThrowIfCancellationRequested();
            if (child.IsFolder)
            {
                await CopyFolderAsync(child, newFolderId, cancellationToken);
            }
            else
            {
                await CopyFileAsync(child, newFolderId, cancellationToken);
            }
        }
    }

    private async Task CopyFileAsync(LanzouItem file, long targetFolderId, CancellationToken cancellationToken)
    {
        if (TryParseSizeBytes(file.Size, out var size) && size > MaxUploadBytes)
        {
            throw new InvalidOperationException($"文件“{file.Name}”超过 100 MB，蓝奏云普通账号无法复制（复制需要重新上传）。");
        }

        var tempDir = Path.Combine(Path.GetTempPath(), "LanzouCopy_" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(tempDir);
        try
        {
            await DownloadFileAsync(file, tempDir, new Progress<int>(_ => { }), cancellationToken);
            var localPath = Path.Combine(tempDir, SanitizeFileName(file.Name));
            if (!File.Exists(localPath))
            {
                localPath = Directory.GetFiles(tempDir).FirstOrDefault() ?? throw new InvalidOperationException("复制：下载文件失败。");
            }

            await UploadFileAsync(localPath, targetFolderId, new Progress<int>(_ => { }), cancellationToken);
        }
        finally
        {
            try { Directory.Delete(tempDir, true); } catch { }
        }
    }

    private static bool TryParseSizeBytes(string? size, out long bytes)
    {
        bytes = 0;
        if (string.IsNullOrWhiteSpace(size)) return false;
        var normalized = size.Trim().Replace(",", "");
        var match = Regex.Match(normalized, @"^(?<n>\d+(?:\.\d+)?)\s*(?<u>[KMGT]?B?|[KMGT])?$", RegexOptions.IgnoreCase);
        if (!match.Success) return false;
        if (!double.TryParse(match.Groups["n"].Value, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out var value)) return false;
        var unit = match.Groups["u"].Value.Trim().ToUpperInvariant();
        var multiplier = unit switch
        {
            "T" or "TB" => 1024d * 1024 * 1024 * 1024,
            "G" or "GB" => 1024d * 1024 * 1024,
            "M" or "MB" => 1024d * 1024,
            "K" or "KB" => 1024d,
            _ => 1d
        };
        bytes = (long)(value * multiplier);
        return true;
    }

    public async Task DownloadFileAsync(LanzouItem item, string targetDirectory, IProgress<int> progress, CancellationToken cancellationToken)
    {
        EnsureLoggedIn();
        progress.Report(0);
        if (item.IsFolder)
        {
            var folderPath = GetAvailableDirectoryPath(targetDirectory, item.Name);
            Directory.CreateDirectory(folderPath);
            var entries = await CollectDownloadEntriesAsync(item.Id, folderPath, cancellationToken);
            if (entries.Count == 0)
            {
                progress.Report(100);
                return;
            }

            var completed = 0;
            foreach (var entry in entries)
            {
                cancellationToken.ThrowIfCancellationRequested();
                if (entry.Item.IsFolder)
                {
                    Directory.CreateDirectory(entry.TargetDirectory);
                    ReportStepProgress(progress, ++completed, entries.Count);
                    continue;
                }

                await DownloadSingleFileAsync(entry.Item, entry.TargetDirectory, new Progress<int>(p =>
                {
                    var mapped = ((completed * 100) + p) / entries.Count;
                    progress.Report(Math.Min(99, mapped));
                }), cancellationToken);
                ReportStepProgress(progress, ++completed, entries.Count);
            }

            progress.Report(100);
            return;
        }

        await DownloadSingleFileAsync(item, targetDirectory, progress, cancellationToken);
    }

    private async Task DownloadSingleFileAsync(LanzouItem item, string targetDirectory, IProgress<int> progress, CancellationToken cancellationToken)
    {
        var directLink = await GetDirectDownloadLinkAsync(item, cancellationToken);
        progress.Report(10);
        using var response = await _http.GetAsync(directLink, HttpCompletionOption.ResponseHeadersRead, cancellationToken);
        response.EnsureSuccessStatusCode();

        var targetPath = GetAvailableDownloadPath(targetDirectory, item.Name);
        await using var remote = await response.Content.ReadAsStreamAsync(cancellationToken);
        await using var local = new FileStream(targetPath, FileMode.Create, FileAccess.Write, FileShare.None, 81920, FileOptions.Asynchronous);

        var total = response.Content.Headers.ContentLength;
        var buffer = new byte[81920];
        long readTotal = 0;
        int read;
        while ((read = await remote.ReadAsync(buffer, cancellationToken)) > 0)
        {
            await local.WriteAsync(buffer.AsMemory(0, read), cancellationToken);
            readTotal += read;
            if (total is > 0)
            {
                progress.Report(Math.Min(99, 10 + (int)(readTotal * 89 / total.Value)));
            }
        }

        progress.Report(100);
    }

    private async Task<List<DownloadEntry>> CollectDownloadEntriesAsync(long folderId, string targetDirectory, CancellationToken cancellationToken)
    {
        var entries = new List<DownloadEntry>();
        var items = await ListCoreAsync(folderId, false, cancellationToken);
        foreach (var child in items)
        {
            cancellationToken.ThrowIfCancellationRequested();
            if (child.IsFolder)
            {
                var childFolder = GetAvailableDirectoryPath(targetDirectory, child.Name);
                entries.Add(new DownloadEntry(child, childFolder));
                entries.AddRange(await CollectDownloadEntriesAsync(child.Id, childFolder, cancellationToken));
            }
            else
            {
                entries.Add(new DownloadEntry(child, targetDirectory));
            }
        }

        return entries;
    }

    private async Task<string> GetSharePageAsync(Uri shareUri, CancellationToken cancellationToken)
    {
        var html = await GetStringWithReferrerAsync(shareUri, null, cancellationToken);

        for (var attempt = 0; attempt < 3 && IsAcwChallenge(html); attempt++)
        {
            var acw = SolveAcwCookie(html);
            if (string.IsNullOrWhiteSpace(acw))
            {
                break;
            }

            _cookies.Add(new Uri(shareUri.GetLeftPart(UriPartial.Authority) + "/"), new Cookie("acw_sc__v2", acw));
            html = await GetStringWithReferrerAsync(shareUri, null, cancellationToken);
        }

        return html;
    }

    private static bool IsAcwChallenge(string html)
    {
        if (!html.Contains("arg1=", StringComparison.Ordinal))
        {
            return false;
        }

        // 挑战页通常没有下载接口和分享内容
        return !html.Contains("ajaxm.php", StringComparison.OrdinalIgnoreCase)
            && !html.Contains("filethetext", StringComparison.OrdinalIgnoreCase)
            && !html.Contains("n_file_infos", StringComparison.OrdinalIgnoreCase);
    }

    private static string GetAvailableDownloadPath(string targetDirectory, string fileName)
    {
        var safeName = SanitizeFileName(fileName);
        var path = Path.Combine(targetDirectory, safeName);
        if (!File.Exists(path))
        {
            return path;
        }

        var name = Path.GetFileNameWithoutExtension(safeName);
        var extension = Path.GetExtension(safeName);
        for (var index = 1; index < 1000; index++)
        {
            path = Path.Combine(targetDirectory, $"{name} ({index}){extension}");
            if (!File.Exists(path))
            {
                return path;
            }
        }

        throw new IOException("下载目录中已有太多同名文件。");
    }

    private static string GetAvailableDirectoryPath(string targetDirectory, string folderName)
    {
        var safeName = SanitizeFileName(folderName);
        var path = Path.Combine(targetDirectory, safeName);
        if (!Directory.Exists(path) && !File.Exists(path))
        {
            return path;
        }

        for (var index = 1; index < 1000; index++)
        {
            path = Path.Combine(targetDirectory, $"{safeName} ({index})");
            if (!Directory.Exists(path) && !File.Exists(path))
            {
                return path;
            }
        }

        throw new IOException("下载目录中已有太多同名文件夹。");
    }

    private static string SanitizeFileName(string fileName)
    {
        var invalid = Path.GetInvalidFileNameChars();
        var sanitized = new string(fileName.Select(ch => invalid.Contains(ch) ? '_' : ch).ToArray()).Trim();
        return string.IsNullOrWhiteSpace(sanitized) ? "download" : sanitized;
    }

    private async Task<string> TryResolveDirectLinkAsync(Uri shareUri, string fileId, string sign, string password, string pageHtml, CancellationToken cancellationToken)
    {
        var ajaxData = Regex.Match(pageHtml, @"var\s+ajaxdata\s*=\s*'(?<v>[^']+)'").Groups["v"].Value;
        var webSign = Regex.Match(pageHtml, @"var\s+a?websigna?\s*=\s*'(?<v>[^']+)'").Groups["v"].Value;
        var webSignKey = Regex.Match(pageHtml, @"var\s+c?websignkeyc?\s*=\s*'(?<v>[^']+)'").Groups["v"].Value;
        var hasWebpage = shareUri.Query.Contains("webpage", StringComparison.OrdinalIgnoreCase);

        var candidates = new List<Dictionary<string, string>>();

        if (hasWebpage || !string.IsNullOrWhiteSpace(webSignKey))
        {
            var full = new Dictionary<string, string>
            {
                ["action"] = "downprocess",
                ["sign"] = sign,
                ["kd"] = "1",
                ["ves"] = "1"
            };

            var signsValue = string.IsNullOrWhiteSpace(ajaxData) ? "?ctdf" : ajaxData;
            var websignKeyValue = string.IsNullOrWhiteSpace(webSignKey) ? signsValue : webSignKey;

            full["signs"] = signsValue;
            full["websignkey"] = websignKeyValue;
            if (!string.IsNullOrWhiteSpace(webSign)) full["websign"] = webSign;
            if (!string.IsNullOrWhiteSpace(password)) full["p"] = password;
            candidates.Add(full);
        }

        var basic = new Dictionary<string, string>
        {
            ["action"] = "downprocess",
            ["sign"] = sign,
            ["kd"] = "1"
        };
        if (!string.IsNullOrWhiteSpace(password)) basic["p"] = password;
        candidates.Add(basic);

        foreach (var data in candidates)
        {
            var direct = await PostResolveDirectLinkAsync(shareUri, fileId, data, cancellationToken);
            if (!string.IsNullOrWhiteSpace(direct))
            {
                return direct;
            }
        }

        return "";
    }

    private async Task<string> PostResolveDirectLinkAsync(Uri shareUri, string fileId, Dictionary<string, string> postData, CancellationToken cancellationToken)
    {
        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Post, new Uri(shareUri, "/ajaxm.php?file=" + fileId));
            request.Headers.Referrer = shareUri;
            request.Headers.Add("X-Requested-With", "XMLHttpRequest");
            request.Headers.TryAddWithoutValidation("Origin", shareUri.GetLeftPart(UriPartial.Authority));
            request.Content = new FormUrlEncodedContent(postData);

            using var response = await _http.SendAsync(request, cancellationToken);
            var text = await response.Content.ReadAsStringAsync(cancellationToken);
            if (!response.IsSuccessStatusCode || text.TrimStart().StartsWith("<", StringComparison.Ordinal))
            {
                return "";
            }

            using var json = JsonDocument.Parse(text);
            if (!IsSuccess(json))
            {
                return "";
            }

            var dom = ReadString(json.RootElement, "dom").TrimEnd('/');
            var url = ReadString(json.RootElement, "url");
            if (string.IsNullOrWhiteSpace(dom) || string.IsNullOrWhiteSpace(url) || url == "0")
            {
                return "";
            }

            return dom + "/file/" + url;
        }
        catch
        {
            return "";
        }
    }

    private async Task<string> GetStringWithReferrerAsync(Uri uri, Uri? referrer, CancellationToken cancellationToken)
    {
        using var request = new HttpRequestMessage(HttpMethod.Get, uri);
        if (referrer != null)
        {
            request.Headers.Referrer = referrer;
        }

        using var response = await _http.SendAsync(request, cancellationToken);
        return await response.Content.ReadAsStringAsync(cancellationToken);
    }

    private async Task UploadFolderContentsAsync(
        string localFolder,
        long remoteFolderId,
        IProgress<int> progress,
        IProgress<string> status,
        int totalSteps,
        Func<int> getCompletedSteps,
        Action<int> setCompletedSteps,
        CancellationToken cancellationToken)
    {
        foreach (var file in Directory.EnumerateFiles(localFolder))
        {
            status.Report("上传文件：" + Path.GetFileName(file));
            var startStep = getCompletedSteps();
            await UploadFileAsync(file, remoteFolderId, new Progress<int>(p =>
            {
                var mapped = ((startStep * 100) + p) / totalSteps;
                progress.Report(Math.Min(99, mapped));
            }), cancellationToken);
            setCompletedSteps(startStep + 1);
            ReportStepProgress(progress, getCompletedSteps(), totalSteps);
        }

        foreach (var folder in Directory.EnumerateDirectories(localFolder))
        {
            status.Report("创建文件夹：" + Path.GetFileName(folder));
            var childId = await CreateFolderAsync(remoteFolderId, Path.GetFileName(folder), "", cancellationToken);
            setCompletedSteps(getCompletedSteps() + 1);
            ReportStepProgress(progress, getCompletedSteps(), totalSteps);
            await UploadFolderContentsAsync(folder, childId, progress, status, totalSteps, getCompletedSteps, setCompletedSteps, cancellationToken);
        }
    }

    private static int CountLocalFolderUploadSteps(string folderPath)
    {
        var fileCount = Directory.EnumerateFiles(folderPath, "*", SearchOption.AllDirectories).Count();
        var folderCount = Directory.EnumerateDirectories(folderPath, "*", SearchOption.AllDirectories).Count();
        return Math.Max(1, 1 + fileCount + folderCount);
    }

    private static void ReportStepProgress(IProgress<int> progress, int completedSteps, int totalSteps)
    {
        progress.Report(Math.Clamp(completedSteps * 100 / Math.Max(1, totalSteps), 0, 100));
    }

    private async Task<JsonDocument> PostJsonAsync(string url, Dictionary<string, string> data, CancellationToken cancellationToken)
    {
        using var response = await _http.PostAsync(url, new FormUrlEncodedContent(data), cancellationToken);
        var text = await response.Content.ReadAsStringAsync(cancellationToken);
        var json = JsonDocument.Parse(text);
        if (IsLoginRequired(json))
        {
            IsLoggedIn = false;
            json.Dispose();
            throw new SessionExpiredException();
        }

        return json;
    }

    private async Task EnsureAccountsChallengeCookieAsync(CancellationToken cancellationToken)
    {
        var loginUri = new Uri(AccountsBaseUri, "accounts.php?action=login&ref=pc.woozooo.com");
        var html = await _http.GetStringAsync(loginUri, cancellationToken);
        if (!html.Contains("arg1=", StringComparison.Ordinal) || html.Contains("id=\"username\"", StringComparison.Ordinal))
        {
            return;
        }

        var acw = SolveAcwCookie(html);
        if (string.IsNullOrWhiteSpace(acw))
        {
            throw new InvalidOperationException("蓝奏云登录防护验证失败，未能生成 acw_sc__v2 Cookie。");
        }

        _cookies.Add(AccountsBaseUri, new Cookie("acw_sc__v2", acw));
        html = await _http.GetStringAsync(loginUri, cancellationToken);
        if (!html.Contains("id=\"username\"", StringComparison.Ordinal))
        {
            throw new InvalidOperationException("蓝奏云登录页仍未通过防护验证，请稍后再试。");
        }
    }

    private static string SolveAcwCookie(string challengeHtml)
    {
        var arg1 = Regex.Match(challengeHtml, "arg1='(?<v>[A-Fa-f0-9]+)'").Groups["v"].Value;
        if (arg1.Length == 0) return "";

        var positions = new[]
        {
            0x0f, 0x23, 0x1d, 0x18, 0x21, 0x10, 0x01, 0x26, 0x0a, 0x09,
            0x13, 0x1f, 0x28, 0x1b, 0x16, 0x17, 0x19, 0x0d, 0x06, 0x0b,
            0x27, 0x12, 0x14, 0x08, 0x0e, 0x15, 0x20, 0x1a, 0x02, 0x1e,
            0x07, 0x04, 0x11, 0x05, 0x03, 0x1c, 0x22, 0x25, 0x0c, 0x24
        };

        var reordered = new char[positions.Length];
        for (var sourceIndex = 0; sourceIndex < arg1.Length; sourceIndex++)
        {
            for (var targetIndex = 0; targetIndex < positions.Length; targetIndex++)
            {
                if (positions[targetIndex] == sourceIndex + 1)
                {
                    reordered[targetIndex] = arg1[sourceIndex];
                }
            }
        }

        var ordered = new string(reordered);
        var result = "";
        for (var i = 0; i < ordered.Length && i < AcwKey.Length; i += 2)
        {
            var left = Convert.ToInt32(ordered.Substring(i, 2), 16);
            var right = Convert.ToInt32(AcwKey.Substring(i, 2), 16);
            result += (left ^ right).ToString("x2");
        }

        return result;
    }

    private void EnsureLoggedIn()
    {
        if (!IsLoggedIn) throw new InvalidOperationException("请先登录蓝奏云。");
    }

    private long ReadUidFromCookies()
    {
        var cookie = _cookies.GetCookies(BaseUri)["ylogin"];
        return cookie != null && long.TryParse(cookie.Value, out var uid) ? uid : 0;
    }

    private void ApplyCookieHeader(string header)
    {
        foreach (var part in header.Split(';', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries))
        {
            var index = part.IndexOf('=');
            if (index <= 0) continue;
            _cookies.Add(BaseUri, new Cookie(part[..index], part[(index + 1)..]));
        }
    }

    private static bool IsLoginRequired(JsonDocument json)
    {
        if (IsSuccess(json)) return false;
        var info = ReadString(json.RootElement, "info");
        return info.Contains("login", StringComparison.OrdinalIgnoreCase)
            && info.Contains("not", StringComparison.OrdinalIgnoreCase);
    }

    private static bool IsSuccess(JsonDocument json)
    {
        return json.RootElement.TryGetProperty("zt", out var zt) && zt.ToString() == "1";
    }

    private static string ReadString(JsonElement element, string name)
    {
        return element.TryGetProperty(name, out var property) ? property.ToString() : "";
    }

    private static long ReadLong(JsonElement element, string name)
    {
        return long.TryParse(ReadString(element, name), out var value) ? value : 0;
    }

    public void Dispose()
    {
        _http.Dispose();
    }

    private sealed class BrowserMultipartUploadContent : HttpContent
    {
        private readonly string _filePath;
        private readonly string _fileName;
        private readonly IReadOnlyDictionary<string, string> _fields;
        private readonly IProgress<int> _progress;
        private readonly string _boundary = "----WebKitFormBoundary" + Guid.NewGuid().ToString("N");

        public BrowserMultipartUploadContent(string filePath, string fileName, IReadOnlyDictionary<string, string> fields, IProgress<int> progress)
        {
            _filePath = filePath;
            _fileName = fileName;
            _fields = fields;
            _progress = progress;

            Headers.ContentType = new MediaTypeHeaderValue("multipart/form-data");
            Headers.ContentType.Parameters.Add(new NameValueHeaderValue("boundary", _boundary));
        }

        protected override Task SerializeToStreamAsync(Stream stream, TransportContext? context)
        {
            return SerializeToStreamAsync(stream, context, CancellationToken.None);
        }

        protected override async Task SerializeToStreamAsync(Stream stream, TransportContext? context, CancellationToken cancellationToken)
        {
            foreach (var field in _fields)
            {
                await WriteUtf8Async(stream, FieldHeader(field.Key, field.Value), cancellationToken);
            }

            await WriteUtf8Async(stream, FileHeader(_fileName), cancellationToken);
            await using (var file = new FileStream(_filePath, FileMode.Open, FileAccess.Read, FileShare.Read, 81920, FileOptions.Asynchronous | FileOptions.SequentialScan))
            {
                var buffer = new byte[81920];
                var totalBytes = Math.Max(1, file.Length);
                long uploadedBytes = 0;
                int read;
                while ((read = await file.ReadAsync(buffer, cancellationToken)) > 0)
                {
                    await stream.WriteAsync(buffer.AsMemory(0, read), cancellationToken);
                    uploadedBytes += read;
                    _progress.Report(Math.Min(99, (int)(uploadedBytes * 99 / totalBytes)));
                }
            }

            await WriteUtf8Async(stream, $"\r\n--{_boundary}--\r\n", cancellationToken);
        }

        protected override bool TryComputeLength(out long length)
        {
            length = 0;
            foreach (var field in _fields)
            {
                length += Encoding.UTF8.GetByteCount(FieldHeader(field.Key, field.Value));
            }

            length += Encoding.UTF8.GetByteCount(FileHeader(_fileName));
            length += new FileInfo(_filePath).Length;
            length += Encoding.UTF8.GetByteCount($"\r\n--{_boundary}--\r\n");
            return true;
        }

        private string FieldHeader(string name, string value)
        {
            return $"--{_boundary}\r\nContent-Disposition: form-data; name=\"{EscapeQuotedHeader(name)}\"\r\n\r\n{value}\r\n";
        }

        private string FileHeader(string fileName)
        {
            return $"--{_boundary}\r\nContent-Disposition: form-data; name=\"upload_file\"; filename=\"{EscapeQuotedHeader(fileName)}\"\r\nContent-Type: application/octet-stream\r\n\r\n";
        }

        private static async Task WriteUtf8Async(Stream stream, string value, CancellationToken cancellationToken)
        {
            var bytes = Encoding.UTF8.GetBytes(value);
            await stream.WriteAsync(bytes, cancellationToken);
        }

        private static string EscapeQuotedHeader(string value)
        {
            return value.Replace("\r", " ").Replace("\n", " ").Replace("\\", "\\\\").Replace("\"", "\\\"");
        }
    }
}
