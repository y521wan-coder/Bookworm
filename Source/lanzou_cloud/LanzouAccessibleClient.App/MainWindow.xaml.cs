using System.Collections.ObjectModel;
using System.Diagnostics;
using System.IO;
using System.Media;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Automation.Peers;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Threading;
using LanzouAccessibleClient.App.Models;
using LanzouAccessibleClient.App.Services;
using Microsoft.Win32;
using System.ComponentModel;
using System.Windows.Forms;
using Clipboard = System.Windows.Clipboard;
using MessageBox = System.Windows.MessageBox;
using OpenFileDialog = Microsoft.Win32.OpenFileDialog;

namespace LanzouAccessibleClient.App;

public partial class MainWindow : Window
{
    private const long NormalShareLimitBytes = 100L * 1024 * 1024;
    private const long UploadLimitBytes = 100L * 1024 * 1024;
    private readonly ILanzouClient _client = new LanzouHttpClient();
    private readonly SecureCredentialStore _credentialStore = new();
    private readonly Stack<long> _folderStack = new();
    private readonly CancellationTokenSource _shutdown = new();
    private readonly NotifyIcon _trayIcon = new();
    private bool _reallyExiting;
    private bool _contextMenuOpenQueued;
    private List<LanzouItem>? _cloudClipboard;
    private bool _cloudClipboardIsCut;

    public ObservableCollection<LanzouItem> Items { get; } = [];
    public ObservableCollection<TransferItem> Transfers { get; } = [];

    protected override void OnSourceInitialized(EventArgs e)
    {
        base.OnSourceInitialized(e);
        var handle = new WindowInteropHelper(this).Handle;
        if (HwndSource.FromHwnd(handle) is HwndSource source)
        {
            source.AddHook(WndProc);
        }

        ComponentDispatcher.ThreadPreprocessMessage += ComponentDispatcher_ThreadPreprocessMessage;
    }

    public MainWindow()
    {
        InitializeComponent();
        Title = $"{AppInfo.ProductName} {AppInfo.DisplayVersion}";
        DataContext = this;
        Loaded += MainWindow_Loaded;
        Closing += MainWindow_Closing;
        Closed += (_, _) => _trayIcon.Dispose();
        _trayIcon.Icon = System.Drawing.SystemIcons.Application;
        _trayIcon.Text = "飞船蓝奏云，正在后台运行";
        var trayMenu = new ContextMenuStrip();
        trayMenu.Items.Add("打开飞船蓝奏云", null, (_, _) => Dispatcher.BeginInvoke(RestoreFromTray));
        trayMenu.Items.Add("退出飞船蓝奏云", null, (_, _) => Dispatcher.BeginInvoke(RequestExit));
        _trayIcon.ContextMenuStrip = trayMenu;
        _trayIcon.DoubleClick += (_, _) => Dispatcher.BeginInvoke(RestoreFromTray);
    }

    private async void MainWindow_Loaded(object sender, RoutedEventArgs e)
    {
        var saved = _credentialStore.Load();
        if (saved != null)
        {
            UsernameBox.Text = saved.Username;
            PasswordBox.Password = saved.Password;
        }

        await TryAutoLoginAsync(saved);
        if (!_client.IsLoggedIn)
        {
            ShowLoginPanel();
            UsernameBox.Focus();
        }
    }

    private async void LoginButton_Click(object sender, RoutedEventArgs e)
    {
        await RunAsync("登录", async token =>
        {
            if (string.IsNullOrWhiteSpace(UsernameBox.Text) || string.IsNullOrWhiteSpace(PasswordBox.Password))
            {
                throw new InvalidOperationException("账号和密码不能为空。");
            }

            await _client.LoginAsync(UsernameBox.Text.Trim(), PasswordBox.Password, token);
            if (RememberPasswordBox.IsChecked == true)
            {
                _credentialStore.Save(UsernameBox.Text.Trim(), PasswordBox.Password);
            }
            await RefreshAsync(-1, token);
            EnterExplorerMode();
            Speak("登录成功，已打开根目录。");
        });
    }

    private async void SavedCookieButton_Click(object sender, RoutedEventArgs e)
    {
        await RunAsync("使用已保存登录", async token =>
        {
            if (!await _client.LoginWithSavedCookieAsync(token))
            {
                throw new InvalidOperationException("没有可用的已保存登录状态，请输入账号密码登录。");
            }

            await RefreshAsync(-1, token);
            EnterExplorerMode();
            Speak("已使用保存的登录状态打开根目录。");
        });
    }

    private async void RefreshButton_Click(object sender, RoutedEventArgs e) => await RefreshCurrentAsync();
    private async void CreateFolderButton_Click(object sender, RoutedEventArgs e) => await CreateFolderAsync();
    private async void UploadFileButton_Click(object sender, RoutedEventArgs e) => await UploadFileAsync();
    private async void UploadFolderButton_Click(object sender, RoutedEventArgs e) => await UploadFolderAsync();
    private async void DownloadButton_Click(object sender, RoutedEventArgs e) => await DownloadSelectedAsync();
    private async void ShareButton_Click(object sender, RoutedEventArgs e) => await ShareSelectedAsync();
    private async void DirectLinkButton_Click(object sender, RoutedEventArgs e) => await CopyDirectLinkSelectedAsync();
    private async void RenameButton_Click(object sender, RoutedEventArgs e) => await RenameSelectedAsync();
    private async void PasswordButton_Click(object sender, RoutedEventArgs e) => await SetPasswordAsync();
    private async void DeleteButton_Click(object sender, RoutedEventArgs e) => await DeleteSelectedAsync();
    private async void PlaySelectedMenuItem_Click(object sender, RoutedEventArgs e) => await PlaySelectedAsync();
    private async void CopySelectedMenuItem_Click(object sender, RoutedEventArgs e) => await CopySelectedAsync();
    private async void CutSelectedMenuItem_Click(object sender, RoutedEventArgs e) => await CutSelectedAsync();
    private async void PasteMenuItem_Click(object sender, RoutedEventArgs e) => await PasteAsync();
    private async void OpenSelectedFolder_Click(object sender, RoutedEventArgs e) => await OpenSelectedFolderAsync();
    private void AboutMenuItem_Click(object sender, RoutedEventArgs e)
    {
        MessageBox.Show(
            this,
            $"{AppInfo.ProductName}\r\n版本：{AppInfo.DisplayVersion} ({AppInfo.Version})\r\n产品标识：{AppInfo.ProductKey}",
            "关于飞船蓝奏云",
            MessageBoxButton.OK,
            MessageBoxImage.Information);
    }

    private void SupportButton_Click(object sender, RoutedEventArgs e)
    {
        var win = new SupportWindow { Owner = this };
        win.ShowDialog();
    }
    private void ExitMenuItem_Click(object sender, RoutedEventArgs e) => RequestExit();

    private void MainWindow_Closing(object? sender, CancelEventArgs e)
    {
        if (_reallyExiting) return;
        e.Cancel = true;
        _trayIcon.Visible = true;
        ShowInTaskbar = false;
        Hide();
        ToolboxWindowFocus.ReturnToToolbox();
    }

    private void RestoreFromTray()
    {
        ShowInTaskbar = true;
        Show();
        WindowState = WindowState.Normal;
        Activate();
        _trayIcon.Visible = false;
    }

    private void RequestExit()
    {
        _reallyExiting = true;
        _trayIcon.Visible = false;
        Close();
    }
    private void ShowLoginMenuItem_Click(object sender, RoutedEventArgs e) => ShowLoginPanel();

    private async void FilesGrid_MouseDoubleClick(object sender, MouseButtonEventArgs e) => await OpenSelectedFolderAsync();

    private void FilesGrid_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        UpdateActionState();
    }

    private async void FilesGrid_KeyDown(object sender, System.Windows.Input.KeyEventArgs e)
    {
        if (e.Key == Key.Enter)
        {
            e.Handled = true;
            await OpenSelectedFolderAsync();
        }
        else if (e.Key == Key.Back && _folderStack.Count > 0)
        {
            e.Handled = true;
            await GoBackAsync();
        }
        else if (e.Key == Key.Apps || (Keyboard.Modifiers == ModifierKeys.Shift && e.Key == Key.F10))
        {
            e.Handled = true;
            QueueOpenFileContextMenu();
        }
        else if (e.Key == Key.F5)
        {
            e.Handled = true;
            await RefreshCurrentAsync();
        }
        else if (e.Key == Key.Delete)
        {
            e.Handled = true;
            await DeleteSelectedAsync();
        }
        else if (e.Key == Key.F2)
        {
            e.Handled = true;
            await RenameSelectedAsync();
        }
        else if (Keyboard.Modifiers == ModifierKeys.Control && e.Key == Key.U)
        {
            e.Handled = true;
            await UploadFileAsync();
        }
        else if (Keyboard.Modifiers == (ModifierKeys.Control | ModifierKeys.Shift) && e.Key == Key.U)
        {
            e.Handled = true;
            await UploadFolderAsync();
        }
        else if (Keyboard.Modifiers == ModifierKeys.Control && e.Key == Key.D)
        {
            e.Handled = true;
            await DownloadSelectedAsync();
        }
        else if (Keyboard.Modifiers == ModifierKeys.Control && e.Key == Key.S)
        {
            e.Handled = true;
            await ShareSelectedAsync();
        }
    }

    private async void Window_PreviewKeyDown(object sender, System.Windows.Input.KeyEventArgs e)
    {
        if (e.Key == Key.Back && Keyboard.Modifiers == ModifierKeys.None)
        {
            if (Keyboard.FocusedElement is System.Windows.Controls.TextBox { IsReadOnly: false } or
                System.Windows.Controls.PasswordBox or
                System.Windows.Controls.ComboBox { IsEditable: true })
                return;

            e.Handled = true;
            if (IsExplorerBrowseMode && _folderStack.Count > 0)
                await GoBackAsync();
            else
                Close();
            return;
        }

        if (ArrowFocusNavigation.KeepOnAction(e))
        {
            e.Handled = true;
            return;
        }

        if (IsExplorerBrowseMode && e.Key == Key.Tab)
        {
            // 资源管理器浏览模式下，Tab 在文件列表和“支持一下”之间切换
            e.Handled = true;
            if (SupportButton.IsKeyboardFocusWithin)
            {
                FocusFileList();
            }
            else
            {
                SupportButton.Focus();
            }
            return;
        }

        if (IsExplorerBrowseMode && Keyboard.Modifiers == ModifierKeys.Control && e.Key == Key.V)
        {
            // 资源管理器浏览模式下，Ctrl+V 粘贴：优先粘贴云盘复制的项目，否则上传剪贴板中的本地文件/文件夹
            e.Handled = true;
            await PasteAsync();
            return;
        }

        if (IsExplorerBrowseMode && Keyboard.Modifiers == ModifierKeys.Control && e.Key == Key.C)
        {
            e.Handled = true;
            await CopySelectedAsync();
            return;
        }

        if (IsExplorerBrowseMode && Keyboard.Modifiers == ModifierKeys.Control && e.Key == Key.X)
        {
            e.Handled = true;
            await CutSelectedAsync();
            return;
        }

        if (IsExplorerBrowseMode && Keyboard.Modifiers == ModifierKeys.Control && e.Key == Key.A)
        {
            e.Handled = true;
            FilesGrid.SelectAll();
            Speak($"已全选 {FilesGrid.SelectedItems.Count} 个项目。");
            return;
        }

        if (Keyboard.Modifiers == ModifierKeys.None && e.Key == Key.F5)
        {
            e.Handled = true;
            await RefreshCurrentAsync();
        }
        else if (Keyboard.Modifiers == ModifierKeys.None && e.Key == Key.Delete)
        {
            e.Handled = true;
            await DeleteSelectedAsync();
        }
        else if (Keyboard.Modifiers == ModifierKeys.None && e.Key == Key.F2)
        {
            e.Handled = true;
            await RenameSelectedAsync();
        }
        else if (Keyboard.Modifiers == ModifierKeys.Alt && e.Key == Key.Left)
        {
            e.Handled = true;
            await GoBackAsync();
        }
        else if (Keyboard.Modifiers == ModifierKeys.Control && e.Key == Key.U)
        {
            e.Handled = true;
            await UploadFileAsync();
        }
        else if (Keyboard.Modifiers == (ModifierKeys.Control | ModifierKeys.Shift) && e.Key == Key.U)
        {
            e.Handled = true;
            await UploadFolderAsync();
        }
        else if (Keyboard.Modifiers == ModifierKeys.Control && e.Key == Key.D)
        {
            e.Handled = true;
            await DownloadSelectedAsync();
        }
        else if (Keyboard.Modifiers == ModifierKeys.Control && e.Key == Key.S)
        {
            e.Handled = true;
            await ShareSelectedAsync();
        }
        else if (e.Key == Key.Apps || (Keyboard.Modifiers == ModifierKeys.Shift && e.Key == Key.F10))
        {
            e.Handled = true;
            QueueOpenFileContextMenu();
        }
    }

    private void Window_PreviewKeyUp(object sender, System.Windows.Input.KeyEventArgs e)
    {
        if (e.Key == Key.Apps)
        {
            e.Handled = true;
            QueueOpenFileContextMenu();
        }
    }

    private void FilesGrid_ContextMenuOpening(object sender, ContextMenuEventArgs e)
    {
        if (FilesGrid.SelectedIndex < 0 && Items.Count > 0)
        {
            FilesGrid.SelectedIndex = 0;
        }
    }

    private void FilesContextMenu_Opened(object sender, RoutedEventArgs e)
    {
        UpdateContextMenuState();
        FocusFirstEnabledMenuItem();
    }

    private IntPtr WndProc(IntPtr hwnd, int msg, IntPtr wParam, IntPtr lParam, ref bool handled)
    {
        handled = ProcessContextMenuMessage(msg, wParam, lParam);
        return IntPtr.Zero;
    }

    private void ComponentDispatcher_ThreadPreprocessMessage(ref MSG msg, ref bool handled)
    {
        if (handled) return;
        handled = ProcessContextMenuMessage(msg.message, msg.wParam, msg.lParam);
    }

    private bool ProcessContextMenuMessage(int msg, IntPtr wParam, IntPtr lParam)
    {
        const int wmKeyDown = 0x0100;
        const int wmSysKeyDown = 0x0104;
        const int wmContextMenu = 0x007B;
        const int vkApps = 0x5D;

        if (!_client.IsLoggedIn || LoginPanel.Visibility == Visibility.Visible)
        {
            return false;
        }

        if ((msg == wmKeyDown || msg == wmSysKeyDown) && wParam.ToInt32() == vkApps)
        {
            QueueOpenFileContextMenu();
            return true;
        }
        else if (msg == wmContextMenu && lParam.ToInt64() == -1)
        {
            QueueOpenFileContextMenu();
            return true;
        }

        return false;
    }

    private async Task OpenSelectedFolderAsync()
    {
        if (FilesGrid.SelectedItem is not LanzouItem item)
        {
            Speak("请先选择文件夹。");
            return;
        }

        if (item.IsFolder)
        {
            _folderStack.Push(_client.CurrentFolderId);
            await RunAsync("进入文件夹", token => RefreshAsync(item.Id, token));
            return;
        }

        // 文件：可播放的用系统默认播放器播放，不可播放的不反应
        if (IsPlayableMedia(item.Name))
        {
            await PlayFileWithDefaultPlayerAsync(item);
        }
    }

    private async Task GoBackAsync()
    {
        if (_folderStack.Count == 0) return;
        var folderId = _folderStack.Pop();
        await RunAsync("返回上级目录", token => RefreshAsync(folderId, token));
    }

    private async Task RefreshCurrentAsync()
    {
        await RunAsync("刷新", token => RefreshAsync(_client.CurrentFolderId, token));
    }

    private async Task RefreshAsync(long folderId, CancellationToken cancellationToken)
    {
        var items = await _client.ListAsync(folderId, cancellationToken);
        Items.Clear();
        foreach (var item in items) Items.Add(item);
        Speak(Items.Count == 0 ? "目录已刷新，当前目录没有文件或文件夹。" : $"目录已刷新，共 {Items.Count} 个项目。");
        if (Items.Count > 0)
        {
            FilesGrid.SelectedIndex = 0;
            FocusFileList();
        }
        UpdateActionState();
    }

    private static readonly HashSet<string> PlayableExtensions = new(StringComparer.OrdinalIgnoreCase)
    {
        // 音频
        ".mp3", ".wav", ".wma", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".aiff", ".aif", ".mid", ".midi",
        // 视频
        ".mp4", ".m4v", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".mpg", ".mpeg", ".3gp", ".ts", ".rm", ".rmvb"
    };

    private static bool IsPlayableMedia(string fileName)
    {
        return PlayableExtensions.Contains(Path.GetExtension(fileName));
    }

    private async Task PlaySelectedAsync()
    {
        if (FilesGrid.SelectedItem is not LanzouItem item || item.IsFolder || !IsPlayableMedia(item.Name))
        {
            return; // 不是可播放的文件就不反应
        }

        await PlayFileWithDefaultPlayerAsync(item);
    }

    private async Task PlayFileWithDefaultPlayerAsync(LanzouItem item)
    {
        var playDir = Path.Combine(Path.GetTempPath(), "LanzouPlay_" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(playDir);
        try
        {
            Speak("正在下载并打开播放：" + item.Name);
            await _client.DownloadFileAsync(item, playDir, new Progress<int>(p => StatusText.Text = $"正在下载用于播放：{item.Name}，{p}%"), _shutdown.Token);
            var localFile = Directory.GetFiles(playDir).FirstOrDefault();
            if (localFile == null)
            {
                throw new InvalidOperationException("播放文件下载失败。");
            }

            Process.Start(new ProcessStartInfo(localFile) { UseShellExecute = true });
            Speak("已开始播放：" + item.Name + "。暂停、继续、音量等请在播放器中操作。");
        }
        catch (Exception ex)
        {
            Speak("打开播放失败：" + ex.Message);
            MessageBox.Show(this, ex.Message, "播放失败", MessageBoxButton.OK, MessageBoxImage.Error);
        }
        finally
        {
            // 播放文件保留在系统临时目录，不立即删除，避免播放器读取中断
        }
    }
    private async Task CopySelectedAsync()
    {
        var selected = FilesGrid.SelectedItems.Cast<LanzouItem>().ToList();
        if (selected.Count == 0)
        {
            Speak("请先选择要复制的文件或文件夹。");
            return;
        }

        _cloudClipboard = selected;
        _cloudClipboardIsCut = false;
        Speak($"已复制 {selected.Count} 个项目。进入目标文件夹后按 Ctrl+V 粘贴。");
        UpdateActionState();
    }

    private async Task CutSelectedAsync()
    {
        var selected = FilesGrid.SelectedItems.Cast<LanzouItem>().ToList();
        if (selected.Count == 0)
        {
            Speak("请先选择要剪切的文件或文件夹。");
            return;
        }

        _cloudClipboard = selected;
        _cloudClipboardIsCut = true;
        Speak($"已剪切 {selected.Count} 个项目。进入目标文件夹后按 Ctrl+V 粘贴。");
        UpdateActionState();
    }

    private async Task PasteAsync()
    {
        if (_cloudClipboard is { Count: > 0 })
        {
            var items = _cloudClipboard.ToList();
            var targetFolderId = _client.CurrentFolderId;
            var isCut = _cloudClipboardIsCut;

            await RunAsync(isCut ? "粘贴移动" : "粘贴复制", async token =>
            {
                Speak(isCut ? $"开始移动：{items.Count} 个项目。" : $"开始复制：{items.Count} 个项目。");
                foreach (var item in items)
                {
                    if (isCut)
                    {
                        await _client.MoveItemAsync(item, targetFolderId, token);
                    }
                    else
                    {
                        await _client.CopyItemAsync(item, targetFolderId, token);
                    }
                }

                if (isCut)
                {
                    _cloudClipboard = null;
                }

                await RefreshAsync(targetFolderId, token);
                Speak(isCut ? $"已移动 {items.Count} 个项目。" : $"已复制 {items.Count} 个项目。");
            });

            UpdateActionState();
            return;
        }

        // 剪贴板中是本地文件/文件夹时，沿用粘贴上传
        await PasteUploadAsync();
    }
    private async Task PasteUploadAsync()
    {
        try
        {
            if (!Clipboard.ContainsFileDropList())
            {
                Speak("剪贴板中没有复制的文件或文件夹。请先在电脑上选中文件或文件夹并按 Ctrl+C。");
                return;
            }

            var paths = Clipboard.GetFileDropList().Cast<string>().ToList();
            if (paths.Count == 0)
            {
                Speak("剪贴板中没有可上传的文件或文件夹。");
                return;
            }

            var files = new List<string>();
            var folders = new List<string>();
            var blockedItems = new List<string>();

            foreach (var path in paths)
            {
                if (System.IO.Directory.Exists(path))
                {
                    var (blockedFile, blockedName) = FindFirstOversizeFile(path);
                    if (blockedFile != null)
                    {
                        blockedItems.Add($"文件夹“{System.IO.Path.GetFileName(path)}”中包含超过 100 MB 的文件“{blockedName}”，蓝奏云普通账号单个文件上传上限为 100 MB，此操作因蓝奏云官方原因受限不能完成。");
                        continue;
                    }

                    folders.Add(path);
                }
                else if (System.IO.File.Exists(path))
                {
                    var info = new System.IO.FileInfo(path);
                    if (info.Length > UploadLimitBytes)
                    {
                        blockedItems.Add($"文件“{info.Name}”大小为 {FormatBytes(info.Length)}，超过蓝奏云普通账号单个文件 100 MB 上限，此操作因蓝奏云官方原因受限不能完成。");
                        continue;
                    }

                    files.Add(path);
                }
            }

            if (blockedItems.Count > 0)
            {
                var blockedMessage = "以下操作因蓝奏云官方上传限制不能完成：\r\n\r\n" + string.Join("\r\n", blockedItems) + "\r\n\r\n如需上传更大文件，请按蓝奏云官方提示开通会员后再试。";
                Speak("部分项目因蓝奏云官方上传限制不能完成。");
                MessageBox.Show(this, blockedMessage, "上传受限", MessageBoxButton.OK, MessageBoxImage.Warning);
            }

            if (files.Count > 0)
            {
                await UploadFilesCoreAsync(files);
            }

            foreach (var folder in folders)
            {
                await UploadFolderCoreAsync(folder);
            }

            if (files.Count == 0 && folders.Count == 0)
            {
                Speak("剪贴板中没有可上传的文件或文件夹。");
            }
        }
        catch (Exception ex)
        {
            Speak("读取剪贴板失败：" + ex.Message);
            MessageBox.Show(this, "无法读取剪贴板内容。\r\n" + ex.Message, "粘贴上传失败", MessageBoxButton.OK, MessageBoxImage.Error);
        }
    }

    private static (string? FilePath, string? FileName) FindFirstOversizeFile(string folderPath)
    {
        try
        {
            foreach (var file in System.IO.Directory.EnumerateFiles(folderPath, "*", System.IO.SearchOption.AllDirectories))
            {
                var info = new System.IO.FileInfo(file);
                if (info.Length > UploadLimitBytes)
                {
                    return (file, info.Name);
                }
            }
        }
        catch
        {
            // 无法枚举的目录跳过，交给上传过程处理
        }

        return (null, null);
    }

    private static string FormatBytes(long bytes)
    {
        if (bytes >= 1024L * 1024 * 1024) return $"{bytes / (1024.0 * 1024 * 1024):0.##} GB";
        if (bytes >= 1024L * 1024) return $"{bytes / (1024.0 * 1024):0.##} MB";
        if (bytes >= 1024L) return $"{bytes / 1024.0:0.##} KB";
        return $"{bytes} B";
    }

    private async Task CreateFolderAsync()
    {
        var prompt = new SimplePrompt("新建文件夹", "请输入文件夹名称") { Owner = this };
        if (prompt.ShowDialog() != true || string.IsNullOrWhiteSpace(prompt.Response)) return;

        await RunAsync("新建文件夹", async token =>
        {
            await _client.CreateFolderAsync(_client.CurrentFolderId, prompt.Response.Trim(), "", token);
            await RefreshAsync(_client.CurrentFolderId, token);
            Speak("文件夹已创建。");
        });
    }

    private async Task UploadFileAsync()
    {
        var dialog = new OpenFileDialog { Multiselect = true, Title = "选择要上传的文件" };
        if (dialog.ShowDialog(this) != true) return;
        await UploadFilesCoreAsync(dialog.FileNames);
    }

    private async Task UploadFilesCoreAsync(IEnumerable<string> filePaths)
    {
        foreach (var file in filePaths)
        {
            var transfer = new TransferItem { Name = System.IO.Path.GetFileName(file), Direction = "上传" };
            Transfers.Add(transfer);
            await RunAsync("上传文件", async token =>
            {
                Speak("开始上传：" + transfer.Name);
                await _client.UploadFileAsync(file, _client.CurrentFolderId, CreateProgressReporter(transfer, "上传"), token);
                transfer.Progress = 100;
                transfer.Status = "上传完成 100%";
                PlayUploadCompleteSound();
                Speak("上传完成：" + transfer.Name);
            });
        }

        await RefreshCurrentAsync();
    }

    private async Task UploadFolderAsync()
    {
        using var dialog = new System.Windows.Forms.FolderBrowserDialog { Description = "选择要上传的文件夹" };
        if (dialog.ShowDialog() != System.Windows.Forms.DialogResult.OK) return;
        await UploadFolderCoreAsync(dialog.SelectedPath);
    }

    private async Task UploadFolderCoreAsync(string folderPath)
    {
        var transfer = new TransferItem { Name = System.IO.Path.GetFileName(folderPath), Direction = "上传文件夹" };
        Transfers.Add(transfer);
        await RunAsync("上传文件夹", async token =>
        {
            Speak("开始上传文件夹：" + transfer.Name);
            await _client.UploadFolderAsync(
                folderPath,
                _client.CurrentFolderId,
                CreateProgressReporter(transfer, "上传文件夹"),
                new Progress<string>(s => transfer.Status = $"{s}，{transfer.Progress}%"),
                token);
            transfer.Progress = 100;
            transfer.Status = "上传文件夹完成 100%";
            PlayUploadCompleteSound();
            Speak("上传文件夹完成：" + transfer.Name);
        });
        await RefreshCurrentAsync();
    }

    private async Task DownloadSelectedAsync()
    {
        if (FilesGrid.SelectedItem is not LanzouItem item)
        {
            Speak("请先选择要下载的文件。");
            return;
        }

        if (!ConfirmLargeShareIfNeeded(item, "下载"))
        {
            return;
        }

        using var dialog = new System.Windows.Forms.FolderBrowserDialog
        {
            Description = "选择下载保存位置，默认是电脑的下载文件夹",
            SelectedPath = GetDownloadsDirectory()
        };
        if (dialog.ShowDialog() != System.Windows.Forms.DialogResult.OK) return;

        var transfer = new TransferItem { Name = item.Name, Direction = "下载" };
        Transfers.Add(transfer);
        await RunAsync("下载", async token =>
        {
            transfer.Status = "准备下载 0%";
            Speak("开始下载：" + transfer.Name);
            await _client.DownloadFileAsync(item, dialog.SelectedPath, CreateProgressReporter(transfer, "下载"), token);
            transfer.Progress = 100;
            transfer.Status = "下载完成 100%";
            PlayDownloadCompleteSound();
            Speak("下载完成：" + transfer.Name);
        });
    }

    private async Task ShareSelectedAsync()
    {
        if (FilesGrid.SelectedItem is not LanzouItem item)
        {
            Speak("请先选择要分享的文件或文件夹。");
            return;
        }

        if (!ConfirmLargeShareIfNeeded(item, "分享"))
        {
            return;
        }

        await RunAsync("复制分享链接", async token =>
        {
            var share = await _client.GetShareInfoAsync(item, token);
            if (item.HasPassword && string.IsNullOrWhiteSpace(share.Password))
            {
                throw new InvalidOperationException("这个项目需要提取码，但蓝奏云接口没有返回提取码。请刷新后再试。");
            }

            var text = FormatShareText(share);
            SetClipboardText(text);
            Speak(string.IsNullOrWhiteSpace(share.Password)
                ? "分享链接已复制到剪贴板。"
                : $"分享链接和提取码已复制到剪贴板。提取码：{share.Password}");
        });
    }

    private async Task CopyDirectLinkSelectedAsync()
    {
        if (FilesGrid.SelectedItem is not LanzouItem item)
        {
            Speak("请先选择文件。");
            return;
        }

        await RunAsync("复制下载直连", token =>
        {
            if (item.IsFolder)
            {
                throw new NotSupportedException("文件夹没有单个下载直连。请使用下载文件夹功能，或复制分享链接。");
            }

            if (!ConfirmLargeShareIfNeeded(item, "生成下载直连"))
            {
                return Task.CompletedTask;
            }

            return CopyDirectLinkAsync(item, token);
        });
    }

    private async Task CopyDirectLinkAsync(LanzouItem item, CancellationToken cancellationToken)
    {
        var directLink = await _client.GetDirectDownloadLinkAsync(item, cancellationToken);
        SetClipboardText(directLink);
        Speak("下载直连已复制到剪贴板。");
    }

    private async Task RenameSelectedAsync()
    {
        if (FilesGrid.SelectedItem is not LanzouItem item)
        {
            Speak("请先选择要重命名的文件或文件夹。");
            return;
        }

        var prompt = new SimplePrompt("重命名", "请输入新名称", item.Name) { Owner = this };
        if (prompt.ShowDialog() != true || string.IsNullOrWhiteSpace(prompt.Response)) return;

        await RunAsync("重命名", async token =>
        {
            await _client.RenameAsync(item, prompt.Response.Trim(), token);
            await RefreshAsync(_client.CurrentFolderId, token);
            Speak("重命名完成。");
        });
    }

    private async Task SetPasswordAsync()
    {
        if (FilesGrid.SelectedItem is not LanzouItem item)
        {
            Speak("请先选择要设置提取码的文件或文件夹。");
            return;
        }

        var prompt = new SimplePrompt("设置提取码", "请输入提取码，留空表示尝试关闭提取码") { Owner = this };
        if (prompt.ShowDialog() != true) return;

        await RunAsync("设置提取码", async token =>
        {
            await _client.SetPasswordAsync(item, prompt.Response.Trim(), token);
            await RefreshAsync(_client.CurrentFolderId, token);
            Speak("提取码设置完成。");
        });
    }

    private async Task DeleteSelectedAsync()
    {
        var selected = FilesGrid.SelectedItems.Cast<LanzouItem>().ToList();
        if (selected.Count == 0)
        {
            Speak("请先选择要删除的文件或文件夹。");
            return;
        }

        var names = selected.Count == 1 ? selected[0].Name : $"{selected.Count} 个项目";
        var confirm = MessageBox.Show(this, $"确认删除 {names}？删除前请确认。", "删除确认", MessageBoxButton.YesNo, MessageBoxImage.Warning, MessageBoxResult.No);
        if (confirm != MessageBoxResult.Yes) return;

        await RunAsync("删除", async token =>
        {
            foreach (var item in selected)
            {
                await _client.DeleteAsync(item, token);
            }
            await RefreshAsync(_client.CurrentFolderId, token);
            Speak("删除完成。");
        });
    }

    private async Task RunAsync(string action, Func<CancellationToken, Task> work, bool showErrors = true)
    {
        try
        {
            Speak(action + "中。");
            await work(_shutdown.Token);
        }
        catch (SessionExpiredException)
        {
            // 蓝奏云会话失效（例如登录过期）：先用保存的账号密码自动重新登录，再重试一次
            Speak(action + "失败：登录已过期，正在重新登录。");
            var relogged = await TryReloginAsync();
            if (relogged)
            {
                try
                {
                    Speak(action + "中。");
                    await work(_shutdown.Token);
                }
                catch (Exception ex)
                {
                    HandleRunError(action, ex, showErrors);
                }
            }
            else
            {
                Speak(action + "失败：登录已过期，请重新登录。");
                if (showErrors)
                {
                    MessageBox.Show(this, "登录已过期，请重新登录。", action + "失败", MessageBoxButton.OK, MessageBoxImage.Error);
                }

                ShowLoginPanel();
            }
        }
        catch (Exception ex)
        {
            HandleRunError(action, ex, showErrors);
        }
        finally
        {
            if (Items.Count > 0)
            {
                FocusFileList();
            }
        }
    }

    private void HandleRunError(string action, Exception ex, bool showErrors)
    {
        Speak(action + "失败：" + ex.Message);
        if (showErrors)
        {
            MessageBox.Show(this, ex.Message, action + "失败", MessageBoxButton.OK, MessageBoxImage.Error);
        }
    }

    private async Task<bool> TryReloginAsync()
    {
        var saved = _credentialStore.Load();
        if (saved == null) return false;
        try
        {
            var folderId = _client.CurrentFolderId;
            await _client.LoginAsync(saved.Username, saved.Password, _shutdown.Token);
            await RefreshAsync(folderId, _shutdown.Token);
            EnterExplorerMode();
            return _client.IsLoggedIn;
        }
        catch
        {
            return false;
        }
    }

    private void Speak(string message)
    {
        StatusText.Text = message;
        var peer = UIElementAutomationPeer.FromElement(StatusText) ?? UIElementAutomationPeer.CreatePeerForElement(StatusText);
        peer?.RaiseNotificationEvent(AutomationNotificationKind.Other, AutomationNotificationProcessing.ImportantMostRecent, message, "StatusText");
    }

    private IProgress<int> CreateProgressReporter(TransferItem transfer, string action)
    {
        const int announcementStep = 25; // 进度播报间隔：25%、50%、75%、100%
        var nextAnnouncement = announcementStep;
        return new Progress<int>(progress =>
        {
            progress = Math.Clamp(progress, 0, 100);
            transfer.Progress = progress;
            transfer.Status = progress >= 100 ? $"{action}完成 100%" : $"{action}中 {progress}%";

            if (progress < nextAnnouncement && progress < 100)
            {
                return;
            }

            Speak($"{action}：{transfer.Name}，{progress}%");
            while (nextAnnouncement <= progress)
            {
                nextAnnouncement += announcementStep;
            }
        });
    }

    private static SoundPlayer? _downloadCompletePlayer;

    private static void PlayDownloadCompleteSound()
    {
        try
        {
            var player = GetDownloadCompletePlayer();
            if (player != null)
            {
                player.Play();
            }
            else
            {
                SystemSounds.Asterisk.Play();
            }
        }
        catch
        {
            SystemSounds.Asterisk.Play();
        }
    }

    private static SoundPlayer? GetDownloadCompletePlayer()
    {
        if (_downloadCompletePlayer != null)
        {
            return _downloadCompletePlayer;
        }

        var resourceName = typeof(MainWindow).Assembly.GetManifestResourceNames()
            .FirstOrDefault(n => n.EndsWith("DownloadComplete.wav", StringComparison.OrdinalIgnoreCase));
        if (resourceName == null)
        {
            return null;
        }

        using var stream = typeof(MainWindow).Assembly.GetManifestResourceStream(resourceName);
        if (stream == null)
        {
            return null;
        }

        var memory = new MemoryStream();
        stream.CopyTo(memory);
        memory.Position = 0;
        _downloadCompletePlayer = new SoundPlayer(memory);
        _downloadCompletePlayer.Load();
        return _downloadCompletePlayer;
    }
    private static void PlayUploadCompleteSound()
    {
        SystemSounds.Asterisk.Play();
    }

    private static string FormatShareText(LanzouShareInfo share)
    {
        if (string.IsNullOrWhiteSpace(share.Password))
        {
            return share.Url;
        }

        return $"链接：{share.Url}\r\n提取码：{share.Password}";
    }

    private static void SetClipboardText(string text)
    {
        Exception? lastError = null;
        for (var attempt = 0; attempt < 5; attempt++)
        {
            try
            {
                Clipboard.SetText(text);
                return;
            }
            catch (Exception ex)
            {
                lastError = ex;
                Thread.Sleep(80);
            }
        }

        throw new InvalidOperationException("剪贴板暂时不可用，请稍后再试。", lastError);
    }

    private bool ConfirmLargeShareIfNeeded(LanzouItem item, string action)
    {
        if (item.IsFolder || !TryParseSizeBytes(item.Size, out var sizeBytes) || sizeBytes <= NormalShareLimitBytes)
        {
            return true;
        }

        var result = MessageBox.Show(
            this,
            $"当前文件大小为 {item.Size}，超过 100 MB。蓝奏云普通账号分享或生成下载直连可能受限，会员账号可能有更高限制。是否继续尝试{action}？",
            "大文件提示",
            MessageBoxButton.YesNo,
            MessageBoxImage.Information,
            MessageBoxResult.Yes);
        if (result != MessageBoxResult.Yes)
        {
            Speak($"{action}已取消。");
            return false;
        }

        return true;
    }

    private static bool TryParseSizeBytes(string size, out long bytes)
    {
        bytes = 0;
        if (string.IsNullOrWhiteSpace(size)) return false;

        var normalized = size.Trim().Replace(",", "");
        var match = System.Text.RegularExpressions.Regex.Match(normalized, @"^(?<n>\d+(?:\.\d+)?)\s*(?<u>[KMGT]?B?|[KMGT])?$", System.Text.RegularExpressions.RegexOptions.IgnoreCase);
        if (!match.Success) return false;

        if (!double.TryParse(match.Groups["n"].Value, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out var value))
        {
            return false;
        }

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

    private static string GetDownloadsDirectory()
    {
        var profile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var downloads = Path.Combine(profile, "Downloads");
        return Directory.Exists(downloads) ? downloads : profile;
    }

    private void FocusFileList()
    {
        Dispatcher.BeginInvoke(() =>
        {
            FilesGrid.Focus();
            if (FilesGrid.SelectedIndex < 0 && Items.Count > 0)
            {
                FilesGrid.SelectedIndex = 0;
            }

            if (FilesGrid.ItemContainerGenerator.ContainerFromIndex(FilesGrid.SelectedIndex) is ListBoxItem item)
            {
                item.Focus();
            }
        }, DispatcherPriority.ContextIdle);
    }

    private void OpenFileContextMenu()
    {
        if (FilesGrid.ContextMenu == null) return;
        if (FilesGrid.SelectedIndex < 0 && Items.Count > 0) FilesGrid.SelectedIndex = 0;
        UpdateContextMenuState();

        if (FilesGrid.ItemContainerGenerator.ContainerFromItem(FilesGrid.SelectedItem) is System.Windows.Controls.ListViewItem selectedItem)
        {
            FilesGrid.ContextMenu.PlacementTarget = selectedItem;
            FilesGrid.ContextMenu.Placement = PlacementMode.Right;
        }
        else
        {
            FilesGrid.ContextMenu.PlacementTarget = FilesGrid;
            FilesGrid.ContextMenu.Placement = PlacementMode.Center;
        }

        FilesGrid.ContextMenu.IsOpen = true;
    }

    private void QueueOpenFileContextMenu()
    {
        if (_contextMenuOpenQueued) return;
        _contextMenuOpenQueued = true;

        Dispatcher.BeginInvoke(() =>
        {
            _contextMenuOpenQueued = false;
            OpenFileContextMenu();
        }, DispatcherPriority.Background);
    }

    private async Task TryAutoLoginAsync(SavedCredentials? saved)
    {
        await RunAsync("自动登录", async token =>
        {
            if (await _client.LoginWithSavedCookieAsync(token))
            {
                await RefreshAsync(-1, token);
                EnterExplorerMode();
                Speak("已自动登录并打开根目录。");
                return;
            }

            if (saved == null) return;
            await _client.LoginAsync(saved.Username, saved.Password, token);
            await RefreshAsync(-1, token);
            EnterExplorerMode();
            Speak("已使用保存的账号密码自动登录。");
        }, showErrors: false);
    }

    private bool IsExplorerBrowseMode =>
        _client.IsLoggedIn && LoginPanel.Visibility != Visibility.Visible;

    private void EnterExplorerMode()
    {
        LoginPanel.Visibility = Visibility.Collapsed;
        MainToolbar.Visibility = Visibility.Collapsed;
        ActionPanel.Visibility = Visibility.Visible;
        UpdateActionState();
        FocusFileList();
    }

    private void ShowLoginPanel()
    {
        LoginPanel.Visibility = Visibility.Visible;
        UsernameBox.Focus();
    }

    private void UpdateContextMenuState()
    {
        UpdateActionState();
    }

    private void UpdateActionState()
    {
        var hasSelection = FilesGrid.SelectedItem is LanzouItem;
        var selectedFolder = FilesGrid.SelectedItem is LanzouItem { IsFolder: true };
        var selectedFile = FilesGrid.SelectedItem is LanzouItem { IsFolder: false };

        ContextOpenFolderItem.IsEnabled = selectedFolder;
        ContextDownloadItem.IsEnabled = hasSelection;
        ContextShareItem.IsEnabled = hasSelection;
        ContextDirectLinkItem.IsEnabled = selectedFile;
        ContextRenameItem.IsEnabled = hasSelection;
        ContextPasswordItem.IsEnabled = hasSelection;
        ContextDeleteItem.IsEnabled = hasSelection;

        ActionOpenFolderButton.IsEnabled = selectedFolder;
        ActionDownloadButton.IsEnabled = hasSelection;
        ActionShareButton.IsEnabled = hasSelection;
        ActionDirectLinkButton.IsEnabled = selectedFile;
        ActionRenameButton.IsEnabled = hasSelection;
        ActionPasswordButton.IsEnabled = hasSelection;
        ActionDeleteButton.IsEnabled = hasSelection;
        ContextCopyItem.IsEnabled = hasSelection;
        ContextCutItem.IsEnabled = hasSelection;
        ContextPasteItem.IsEnabled = _cloudClipboard is { Count: > 0 } || Clipboard.ContainsFileDropList();
        var selectedPlayable = FilesGrid.SelectedItem is LanzouItem { IsFolder: false } playable && IsPlayableMedia(playable.Name);
        PlayMenuItem.IsEnabled = selectedPlayable;
        ContextPlayItem.IsEnabled = selectedPlayable;
    }

    private void FocusFirstEnabledMenuItem()
    {
        Dispatcher.BeginInvoke(() =>
        {
            var firstEnabled = FilesContextMenu.Items
                .OfType<System.Windows.Controls.MenuItem>()
                .FirstOrDefault(x => x.IsEnabled);
            firstEnabled?.Focus();
        }, DispatcherPriority.ContextIdle);
    }
}
