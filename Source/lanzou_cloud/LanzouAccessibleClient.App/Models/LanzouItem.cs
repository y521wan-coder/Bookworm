namespace LanzouAccessibleClient.App.Models;

public sealed class LanzouItem
{
    public required long Id { get; init; }
    public required string Name { get; init; }
    public required bool IsFolder { get; init; }
    public string Kind => IsFolder ? "文件夹" : "文件";
    public string Size { get; init; } = "";
    public string Time { get; init; } = "";
    public bool HasPassword { get; init; }
    public bool HasDescription { get; init; }
    public string ShareStatus => HasPassword ? "有提取码" : "无提取码";
    public string ScreenReaderSummary => $"{Name}{Kind}，{Size}，{Time}，{ShareStatus}";
}
