using AccessibleVideoToText.Infrastructure;

namespace AccessibleVideoToText.Tests;

[TestClass]
public sealed class DownloadResumeStoreTests
{
    private sealed class TestDirectory : IDisposable
    {
        public TestDirectory()
        {
            Path = System.IO.Path.Combine(
                System.IO.Path.GetTempPath(),
                "feichuan-resume-tests-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(Path);
        }

        public string Path { get; }

        public void Dispose()
        {
            Directory.Delete(Path, recursive: true);
        }
    }

    [TestMethod]
    public async Task SaveLoadAndClear_RoundTripsConfirmedChoices()
    {
        using var directory = new TestDirectory();
        var paths = new LocalDataPaths(directory.Path);
        var store = new DownloadResumeStore(paths);
        var pending = new PendingDownloadResume(
            "https://youtu.be/aVYukZuTQNk?si=share",
            ProcessingMode: 2,
            QualityPreference: "height_720",
            InteractiveDouyinLogin: false,
            DouyinNoteContent: "audio_only",
            BatchChoice: "incremental",
            PlaylistMode: "all");

        Assert.IsTrue(await store.TrySaveAsync(pending, CancellationToken.None));
        var restored = await store.LoadAsync(CancellationToken.None);

        Assert.IsNotNull(restored);
        Assert.AreEqual(pending.Input, restored.Input);
        Assert.AreEqual("incremental", restored.BatchChoice);
        Assert.AreEqual("all", restored.PlaylistMode);
        Assert.IsTrue(File.Exists(paths.DownloadResumeFile));

        await store.ClearAsync(CancellationToken.None);
        Assert.IsFalse(File.Exists(paths.DownloadResumeFile));
    }

    [TestMethod]
    public async Task TrySave_RejectsSignedOrTokenizedUrlsWithoutWritingThem()
    {
        using var directory = new TestDirectory();
        var paths = new LocalDataPaths(directory.Path);
        var store = new DownloadResumeStore(paths);
        var sensitive = new PendingDownloadResume(
            "https://media.example/video.mp4?token=secret-value",
            0,
            "best",
            false,
            "audio_only");

        Assert.IsFalse(await store.TrySaveAsync(sensitive, CancellationToken.None));
        Assert.IsFalse(File.Exists(paths.DownloadResumeFile));
    }

    [TestMethod]
    public void CanPersistInput_AcceptsShareTextAndRejectsNonUrlText()
    {
        Assert.IsTrue(DownloadResumeStore.CanPersistInput(
            "分享视频 https://www.youtube.com/watch?v=aVYukZuTQNk&list=PL123"));
        Assert.IsFalse(DownloadResumeStore.CanPersistInput("这不是链接"));
    }
}
