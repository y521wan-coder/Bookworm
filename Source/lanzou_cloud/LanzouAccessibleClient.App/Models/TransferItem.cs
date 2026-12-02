using System.ComponentModel;
using System.Runtime.CompilerServices;

namespace LanzouAccessibleClient.App.Models;

public sealed class TransferItem : INotifyPropertyChanged
{
    private int _progress;
    private string _status = "等待";

    public required string Name { get; init; }
    public required string Direction { get; init; }

    public int Progress
    {
        get => _progress;
        set
        {
            value = Math.Clamp(value, 0, 100);
            if (_progress == value) return;
            _progress = value;
            OnPropertyChanged();
            OnPropertyChanged(nameof(ProgressText));
            OnPropertyChanged(nameof(ScreenReaderSummary));
        }
    }

    public string Status
    {
        get => _status;
        set
        {
            if (_status == value) return;
            _status = value;
            OnPropertyChanged();
            OnPropertyChanged(nameof(ScreenReaderSummary));
        }
    }

    public string ProgressText => $"{Progress}%";

    public string ScreenReaderSummary => $"{Direction}，{Name}，{Status}，{Progress}%";

    public event PropertyChangedEventHandler? PropertyChanged;

    private void OnPropertyChanged([CallerMemberName] string? propertyName = null)
    {
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
    }
}
