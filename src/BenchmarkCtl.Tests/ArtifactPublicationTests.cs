using System.Formats.Tar;
using System.IO.Compression;
using System.Net;
using System.Text.Json;

namespace BenchmarkCtl.Tests;

public sealed class ArtifactPublicationTests
{
    private static readonly string Commit = new('a', 40);
    private static readonly RuntimePin Runtime = new("10.0.15", "https://example.invalid/runtime.tar.gz", new string('b', 128));

    [Fact]
    public async Task PackageIsDeterministicAndContainsRelativeRegularFiles()
    {
        var ct = TestContext.Current.CancellationToken;
        using var package = new Fixture();
        await package.PackAsync("repository", ct);
        var (first, date) = await ArtifactPackage.ValidateAsync(package.Work, Runtime, Commit, "repository", ct);
        Assert.NotNull(date);
        var longName = new string('a', 120);
        var serverArchive = Path.Combine(package.Work, "cache", first.Server.Sha256 + ".tar.gz");
        await using (var file = File.OpenRead(serverArchive))
        await using (var gzip = new GZipStream(file, CompressionMode.Decompress))
        {
            var header = new byte[512];
            await gzip.ReadExactlyAsync(header, ct);
            Assert.Equal((byte)'x', header[156]);
            Assert.Equal("PaxHeader", System.Text.Encoding.ASCII.GetString(header, 0, 100).TrimEnd('\0'));
        }
        await using (var file = File.OpenRead(serverArchive))
        await using (var gzip = new GZipStream(file, CompressionMode.Decompress))
        await using (var reader = new TarReader(gzip))
        {
            var names = new List<string>();
            while (await reader.GetNextEntryAsync(cancellationToken: ct) is { } entry)
            {
                Assert.Equal(TarEntryType.RegularFile, entry.EntryType);
                Assert.Equal(TarEntryFormat.Pax, entry.Format);
                Assert.Equal(DateTimeOffset.UnixEpoch, entry.ModificationTime);
                names.Add(entry.Name);
            }
            Assert.Equal(["PerformanceTest.Server.dll", "PerformanceTest.Server.runtimeconfig.json", "nested/" + longName], names);
        }
        await package.PackAsync("repository", ct);
        var (second, _) = await ArtifactPackage.ValidateAsync(package.Work, Runtime, Commit, "repository", ct);
        Assert.Equal(first, second);
    }

    [Fact]
    public async Task PublicationRetriesIdenticalBytesAndOmitsTheDefaultBuildVariant()
    {
        var ct = TestContext.Current.CancellationToken;
        using var package = new Fixture();
        await package.PackAsync("repository", ct);
        var calls = new List<(string Path, byte[] Body)>();
        using var client = new HttpClient(new Handler(async (request, token) =>
        {
            Assert.Equal("Bearer", request.Headers.Authorization?.Scheme);
            Assert.Equal("fixture-token", request.Headers.Authorization?.Parameter);
            Assert.Equal("http://127.0.0.1:5088", request.Headers.GetValues("Origin").Single());
            var bytes = await request.Content!.ReadAsByteArrayAsync(token);
            var path = request.RequestUri!.AbsolutePath;
            calls.Add((path, bytes));
            if (path.EndsWith("/publications"))
            {
                using var json = JsonDocument.Parse(bytes);
                Assert.False(json.RootElement.TryGetProperty("buildVariant", out _));
                Assert.Equal(Commit, json.RootElement.GetProperty("commit").GetString());
                Assert.Equal("aspnetcore-10-0-15-linux-x64-v1", json.RootElement.GetProperty("runtime").GetString());
                return Reply($$"""{"commit":"{{Commit}}"}""");
            }
            Assert.EndsWith(Receipt.Hash(bytes), path);
            return calls.Count == 1 ? new HttpResponseMessage(HttpStatusCode.ServiceUnavailable) : Reply("{}");
        }));
        var local = new Uri("http://127.0.0.1:5088/local-api/publisher/");
        await new ArtifactPublication(client, local, true).PublishAsync(package.Work, Runtime, "aspnetcore-10-0-15-linux-x64-v1",
            Commit, "repository", _ => Task.FromResult("fixture-token"), ct);
        Assert.Equal(4, calls.Count);
        Assert.Equal(calls[0].Path, calls[1].Path);
        Assert.Equal(calls[0].Body, calls[1].Body);
    }

    [Fact]
    public async Task WrongVariantAndTamperedArchivesAreRejectedBeforeObtainingCredentials()
    {
        var ct = TestContext.Current.CancellationToken;
        using var package = new Fixture();
        await package.PackAsync("nuget-client-6-1-4", ct);
        var (manifest, _) = await ArtifactPackage.ValidateAsync(package.Work, Runtime, Commit, "nuget-client-6-1-4", ct);
        using var client = new HttpClient(new Handler((_, _) => throw new InvalidOperationException("Unexpected request")));
        var publication = new ArtifactPublication(client, new Uri("https://publisher.example/"), false);
        Task PublishAsync(string variant) => publication.PublishAsync(package.Work, Runtime, "net10", Commit, variant,
            _ => throw new InvalidOperationException("Unexpected credential acquisition"), ct);
        Assert.Equal("BuildVariantMismatch", (await Assert.ThrowsAsync<ApiFault>(() => PublishAsync("repository"))).Code);
        await File.WriteAllTextAsync(Path.Combine(package.Work, "cache", manifest.Client.Sha256 + ".tar.gz"), "changed", ct);
        Assert.Equal("ArchiveDigestMismatch", (await Assert.ThrowsAsync<ApiFault>(() => PublishAsync("nuget-client-6-1-4"))).Code);
    }

    [Fact]
    public async Task PublisherExchangesGitHubIdentityOnlyForItsEntraAudience()
    {
        var values = new Dictionary<string, string>
        {
            ["BENCHMARK_TENANT"] = "10000000-0000-0000-0000-000000000001",
            ["BENCHMARK_CLIENT"] = "10000000-0000-0000-0000-000000000002",
            ["BENCHMARK_AUDIENCE"] = "10000000-0000-0000-0000-000000000003",
            ["ACTIONS_ID_TOKEN_REQUEST_URL"] = "https://vstoken.actions.githubusercontent.com/token?api-version=2&audience=wrong",
            ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"] = "github-secret"
        };
        var calls = 0;
        using var client = new HttpClient(new Handler(async (request, token) =>
        {
            calls++;
            if (calls == 1)
            {
                Assert.Equal("vstoken.actions.githubusercontent.com", request.RequestUri!.Host);
                Assert.Contains("audience=api%3A%2F%2FAzureADTokenExchange", request.RequestUri.Query);
                Assert.DoesNotContain("wrong", request.RequestUri.Query);
                Assert.Equal("github-secret", request.Headers.Authorization?.Parameter);
                return Reply("""{"value":"github-assertion"}""");
            }
            Assert.Equal("login.microsoftonline.com", request.RequestUri!.Host);
            Assert.StartsWith("/" + values["BENCHMARK_TENANT"] + "/", request.RequestUri.AbsolutePath);
            Assert.Null(request.Headers.Authorization);
            var form = await request.Content!.ReadAsStringAsync(token);
            Assert.Contains("scope=" + values["BENCHMARK_AUDIENCE"] + "%2F.default", form);
            Assert.Contains("client_assertion=github-assertion", form);
            return Reply("""{"access_token":"publisher-token"}""");
        }));
        var ct = TestContext.Current.CancellationToken;
        Assert.Equal("publisher-token", await PublisherCredential.FromGitHubAsync(client, values.GetValueOrDefault, ct));
        values["ACTIONS_ID_TOKEN_REQUEST_URL"] = "https://other.example/token";
        Assert.Equal("InvalidOidcEndpoint", (await Assert.ThrowsAsync<ApiFault>(
            () => PublisherCredential.FromGitHubAsync(client, values.GetValueOrDefault, ct))).Code);
        Assert.Equal(2, calls);
    }

    private static HttpResponseMessage Reply(string body) => new(HttpStatusCode.OK) { Content = new StringContent(body) };

    private sealed class Handler(Func<HttpRequestMessage, CancellationToken, Task<HttpResponseMessage>> handle) : HttpMessageHandler
    {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
            => handle(request, cancellationToken);
    }

    private sealed class Fixture : IDisposable
    {
        private readonly string directory = Directory.CreateTempSubdirectory("bench-").FullName;
        internal string Work => Path.Combine(directory, "work");

        internal Fixture()
        {
            foreach (var (role, entry) in new[] { ("server", "PerformanceTest.Server"), ("client", "PerformanceTest.Client") })
            {
                var roleDirectory = Directory.CreateDirectory(Path.Combine(directory, role)).FullName;
                File.WriteAllText(Path.Combine(roleDirectory, entry + ".dll"), "fixture");
                var core = new { name = "Microsoft.NETCore.App", version = Runtime.Version };
                object options = role == "server"
                    ? new { frameworks = new[] { core, new { name = "Microsoft.AspNetCore.App", version = Runtime.Version } } }
                    : new { framework = core };
                File.WriteAllText(Path.Combine(roleDirectory, entry + ".runtimeconfig.json"),
                    JsonSerializer.Serialize(new { runtimeOptions = options }));
                var nested = Directory.CreateDirectory(Path.Combine(roleDirectory, "nested")).FullName;
                File.WriteAllText(Path.Combine(nested, new string('a', 120)), "long path");
            }
        }

        internal Task PackAsync(string variant, CancellationToken ct) => ArtifactPackage.PackAsync(directory, Work, Runtime, Commit, variant, ct);

        public void Dispose() => Directory.Delete(directory, recursive: true);
    }
}
