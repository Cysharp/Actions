using System.Formats.Tar;
using System.Globalization;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace BenchmarkCtl;

internal sealed record RuntimePin(string Version, string Url, string Sha512);

internal sealed record PackageArtifact(string Url, string Sha256);

internal sealed record PackageManifest(int SchemaVersion, string TargetCommit, RuntimePin Runtime, PackageArtifact Server, PackageArtifact Client);

internal sealed record BuildMetadata(string BuildDate, string BuildVariant = "repository");

internal static class ArtifactPackage
{
    internal const long MaximumUploadBytes = 64 * 1024 * 1024;
    private const long MaximumArchiveBytes = 256 * 1024 * 1024;
    private const long MaximumPublishBytes = 1024L * 1024 * 1024;
    private const string ArchiveBase = "https://localtest.blob.core.windows.net/benchmarks/";

    internal static bool ValidVariant(string value) => value is "repository" or "nuget-client-6-1-4" or "nuget-server-6-1-4";

    internal static RuntimePin ReadRuntime(string path)
    {
        var runtime = ReadJson<RuntimePin>(path, 8192);
        if (string.IsNullOrEmpty(runtime.Version) || !Uri.TryCreate(runtime.Url, UriKind.Absolute, out var url)
            || url.Scheme != "https" || url.UserInfo.Length != 0 || url.Query.Length != 0 || url.Fragment.Length != 0
            || !Receipt.Hex(runtime.Sha512, 128))
            throw new ApiFault("InvalidRuntimePin");
        return runtime;
    }

    internal static async Task PackAsync(string source, string work, RuntimePin runtime, string commit, string variant, CancellationToken ct)
    {
        if (!Receipt.Hex(commit, 40) || !ValidVariant(variant)) throw new ApiFault("InvalidPackageIdentity");
        RejectLink(Directory.CreateDirectory(work));
        RejectLink(new DirectoryInfo(source));
        var cache = Directory.CreateDirectory(Path.Combine(work, "cache"));
        RejectLink(cache);
        var manifestPath = Path.Combine(work, "artifact-manifest.json");
        // A partial repackage must not leave a previous manifest eligible for publication.
        File.Delete(manifestPath);
        var server = await PackRoleAsync(source, cache.FullName, runtime, "server", ct);
        var client = await PackRoleAsync(source, cache.FullName, runtime, "client", ct);
        var date = DateTimeOffset.UtcNow.ToOffset(TimeSpan.FromHours(9)).ToString("yyyy-MM-dd", CultureInfo.InvariantCulture);
        var metadata = variant == "repository" ? (object)new { buildDate = date } : new { buildDate = date, buildVariant = variant };
        await SaveAsync(work, "build-metadata.json", metadata, ct);
        var manifest = new PackageManifest(1, commit, runtime, server, client);
        await SaveAsync(work, "artifact-manifest.json", manifest, ct);
    }

    private static async Task SaveAsync<T>(string work, string file, T value, CancellationToken ct)
    {
        var temporary = Path.Combine(work, Guid.NewGuid().ToString("N") + ".tmp");
        try
        {
            await File.WriteAllBytesAsync(temporary, JsonSerializer.SerializeToUtf8Bytes(value, Receipt.Json), ct);
            File.Move(temporary, Path.Combine(work, file), overwrite: true);
        }
        finally { File.Delete(temporary); }
    }

    internal static async Task<(PackageManifest Manifest, string? BuildDate)> ValidateAsync(
        string work, RuntimePin runtime, string commit, string expectedVariant, CancellationToken ct)
    {
        var manifest = ReadJson<PackageManifest>(Path.Combine(work, "artifact-manifest.json"), 8192);
        if (manifest.SchemaVersion != 1 || !Receipt.Hex(commit, 40) || manifest.TargetCommit != commit || manifest.Runtime != runtime
            || manifest.Server is null || manifest.Client is null || !ValidVariant(expectedVariant))
            throw new ApiFault("InvalidPackageIdentity");
        var metadataPath = Path.Combine(work, "build-metadata.json");
        string? buildDate = null;
        var variant = "repository";
        if (File.Exists(metadataPath))
        {
            var metadata = ReadJson<BuildMetadata>(metadataPath, 256);
            if (!DateOnly.TryParseExact(metadata.BuildDate, "yyyy-MM-dd", CultureInfo.InvariantCulture, DateTimeStyles.None, out _))
                throw new ApiFault("InvalidBuildDate");
            buildDate = metadata.BuildDate;
            variant = metadata.BuildVariant;
        }
        if (variant != expectedVariant) throw new ApiFault("BuildVariantMismatch");
        foreach (var artifact in new[] { manifest.Server, manifest.Client })
        {
            if (!Receipt.Hex(artifact.Sha256, 64) || artifact.Url != ArchiveBase + artifact.Sha256 + ".tar.gz")
                throw new ApiFault("InvalidPackageIdentity");
            await using var archive = await OpenVerifiedAsync(work, artifact.Sha256, ct);
        }
        return (manifest, buildDate);
    }

    internal static async Task<FileStream> OpenVerifiedAsync(string work, string digest, CancellationToken ct)
    {
        var cache = new DirectoryInfo(Path.Combine(work, "cache"));
        RejectLink(cache);
        var archive = new FileInfo(Path.Combine(cache.FullName, digest + ".tar.gz"));
        RejectLink(archive);
        var stream = archive.OpenRead();
        try
        {
            if (stream.Length is <= 0 or > MaximumUploadBytes) throw new ApiFault("InvalidArchiveSize");
            if (Convert.ToHexStringLower(await SHA256.HashDataAsync(stream, ct)) != digest) throw new ApiFault("ArchiveDigestMismatch");
            stream.Position = 0;
            return stream;
        }
        catch { await stream.DisposeAsync(); throw; }
    }

    private static async Task<PackageArtifact> PackRoleAsync(string source, string cache, RuntimePin runtime, string role, CancellationToken ct)
    {
        var directory = new DirectoryInfo(Path.Combine(source, role));
        RejectLink(directory);
        var entry = role == "server" ? "PerformanceTest.Server" : "PerformanceTest.Client";
        if (!File.Exists(Path.Combine(directory.FullName, entry + ".dll"))) throw new ApiFault("MissingEntryPoint");
        ValidateFrameworks(Path.Combine(directory.FullName, entry + ".runtimeconfig.json"), runtime.Version, role);
        var files = PublishFiles(directory);
        var temporary = Path.Combine(cache, Guid.NewGuid().ToString("N") + ".tmp");
        var tarPath = Path.Combine(cache, Guid.NewGuid().ToString("N") + ".tmp");
        try
        {
            await using (var raw = new FileStream(tarPath, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.None))
            {
                await using (var tar = new TarWriter(raw, TarEntryFormat.Pax, leaveOpen: true))
                {
                    foreach (var file in files)
                    {
                        var name = Path.GetRelativePath(directory.FullName, file.FullName).Replace(Path.DirectorySeparatorChar, '/');
                        if (name.Contains('\\')) throw new ApiFault("InvalidArchivePath");
                        await using var data = file.OpenRead();
                        var mode = UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.GroupRead | UnixFileMode.OtherRead;
                        if (!OperatingSystem.IsWindows() &&
                            (File.GetUnixFileMode(file.FullName) & (UnixFileMode.UserExecute | UnixFileMode.GroupExecute | UnixFileMode.OtherExecute)) != 0)
                            mode |= UnixFileMode.UserExecute | UnixFileMode.GroupExecute | UnixFileMode.OtherExecute;
                        await tar.WriteEntryAsync(new PaxTarEntry(TarEntryType.RegularFile, name,
                            [new("atime", "0"), new("ctime", "0")])
                        {
                            DataStream = data, Mode = mode, Uid = 0, Gid = 0, UserName = "", GroupName = "",
                            ModificationTime = DateTimeOffset.UnixEpoch
                        }, ct);
                    }
                }
                raw.Position = 0;
                await using var output = File.Create(temporary);
                await using var gzip = new GZipStream(output, CompressionLevel.SmallestSize);
                await WriteStableTarAsync(raw, gzip, ct);
            }
            if (new FileInfo(temporary).Length > MaximumArchiveBytes) throw new ApiFault("InvalidArchiveSize");
            string digest;
            await using (var data = File.OpenRead(temporary))
                digest = Convert.ToHexStringLower(await SHA256.HashDataAsync(data, ct));
            var nameInCache = digest + ".tar.gz";
            File.Move(temporary, Path.Combine(cache, nameInCache), overwrite: true);
            return new(ArchiveBase + nameInCache, digest);
        }
        finally
        {
            File.Delete(tarPath);
            File.Delete(temporary);
        }
    }

    private static async Task WriteStableTarAsync(Stream raw, Stream output, CancellationToken ct)
    {
        const int blockSize = 512;
        var header = new byte[blockSize];
        var payload = new byte[64 * 1024];
        while (raw.Position < raw.Length)
        {
            await raw.ReadExactlyAsync(header, ct);
            if (header[156] == (byte)'x')
            {
                // TarWriter puts the process ID in PAX metadata header names. That name is not extracted.
                header.AsSpan(0, 100).Clear();
                "PaxHeader"u8.CopyTo(header);
                header.AsSpan(148, 8).Fill((byte)' ');
                var checksum = header.Sum(value => (int)value);
                Encoding.ASCII.GetBytes(Convert.ToString(checksum, 8).PadLeft(6, '0'), header.AsSpan(148, 6));
                header[154] = 0;
            }
            await output.WriteAsync(header, ct);
            var octal = Encoding.ASCII.GetString(header, 124, 12).Trim('\0', ' ');
            var length = octal.Length == 0 ? 0 : Convert.ToInt64(octal, 8);
            var remaining = (length + blockSize - 1) / blockSize * blockSize;
            while (remaining > 0)
            {
                var count = (int)Math.Min(remaining, payload.Length);
                await raw.ReadExactlyAsync(payload.AsMemory(0, count), ct);
                await output.WriteAsync(payload.AsMemory(0, count), ct);
                remaining -= count;
            }
        }
    }

    private static List<FileInfo> PublishFiles(DirectoryInfo directory)
    {
        var files = new List<FileInfo>();
        var pending = new Stack<DirectoryInfo>();
        pending.Push(directory);
        long bytes = 0;
        while (pending.TryPop(out var current))
        {
            foreach (var item in current.EnumerateFileSystemInfos())
            {
                RejectLink(item);
                if (item is DirectoryInfo child) pending.Push(child);
                else if (item is FileInfo file)
                {
                    files.Add(file);
                    bytes += file.Length;
                    if (files.Count > 20000 || bytes > MaximumPublishBytes) throw new ApiFault("PublishOutputTooLarge");
                }
            }
        }
        files.Sort((left, right) => StringComparer.Ordinal.Compare(left.FullName, right.FullName));
        return files;
    }

    private static void ValidateFrameworks(string path, string version, string role)
    {
        var options = ReadJson<JsonElement>(path, 16384).GetProperty("runtimeOptions");
        var frameworks = options.TryGetProperty("frameworks", out var array)
            ? array.EnumerateArray().ToArray()
            : options.TryGetProperty("framework", out var single) ? [single] : [];
        var actual = frameworks.ToDictionary(entry => entry.GetProperty("name").GetString()!, entry => entry.GetProperty("version").GetString());
        if (actual.GetValueOrDefault("Microsoft.NETCore.App") != version ||
            (role == "server" ? actual.Count != 2 || actual.GetValueOrDefault("Microsoft.AspNetCore.App") != version : actual.Count != 1))
            throw new ApiFault("RuntimeMismatch");
    }

    private static T ReadJson<T>(string path, int limit)
    {
        var file = new FileInfo(path);
        RejectLink(file);
        using var input = file.OpenRead();
        if (input.Length is <= 0 || input.Length > limit) throw new ApiFault("InvalidPackageData");
        var data = new byte[(int)input.Length];
        input.ReadExactly(data);
        if (input.ReadByte() != -1) throw new ApiFault("InvalidPackageData");
        return JsonSerializer.Deserialize<T>(data, Receipt.Json) ?? throw new ApiFault("InvalidPackageData");
    }

    private static void RejectLink(FileSystemInfo entry)
    {
        if ((entry.Attributes & FileAttributes.ReparsePoint) != 0) throw new ApiFault("LinkedPackageFile");
    }
}
