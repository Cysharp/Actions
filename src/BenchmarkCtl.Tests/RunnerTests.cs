using System.Net;
using System.Text;
using System.Text.Json;

namespace BenchmarkCtl.Tests;

public sealed class RunnerTests
{
    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task ManagedRunRetriesLostResponsesAndSavesOnlyPublicMeasurements(bool loseResponses)
    {
        using var lab = new Lab(loseResponses);
        var result = await lab.Runner.ExecuteAsync(lab.State, lab.StateFile, lab.ResultFile, TestContext.Current.CancellationToken);
        Assert.Equal("Succeeded", lab.Server.Phase);
        Assert.Equal(1, lab.Server.Starts);
        Assert.Equal(1, lab.Server.Completions);
        Assert.True(lab.Server.Heartbeats > 0);
        Assert.Equal(lab.State.RunId, result.GetProperty("runId").GetString());
        Assert.DoesNotContain("private", File.ReadAllText(lab.ResultFile));
        Assert.DoesNotContain(lab.State.Proof, File.ReadAllText(lab.ResultFile));
        Assert.Single(lab.Server.Proofs.Distinct());
        Assert.Equal(43, lab.State.Proof.Length);
        Assert.Single(lab.Server.SubmissionKeys.Distinct());
        var reopened = Receipt.Open(lab.StateFile, lab.State.Endpoint, lab.State.Request, 10);
        Assert.Equal(lab.State.Proof, reopened.Proof);
        Assert.Equal(lab.State.Deadline, reopened.Deadline);
    }

    [Fact]
    public async Task CancellationDuringPreparationUsesIndependentCleanupToken()
    {
        using var lab = new Lab(); lab.Server.Hold = true;
        using var stop = new CancellationTokenSource(TimeSpan.FromMilliseconds(150));
        await Assert.ThrowsAnyAsync<OperationCanceledException>(() => lab.Runner.ExecuteAsync(lab.State, lab.StateFile, lab.ResultFile, stop.Token));
        Assert.Equal("Canceled", lab.Server.Phase);
        Assert.False(File.Exists(lab.ResultFile));
    }

    [Fact]
    public async Task ResultMismatchNeverCompletesSuccessfully()
    {
        using var lab = new Lab(); lab.Server.WrongResult = true;
        Assert.Equal("InvalidResult", (await Assert.ThrowsAsync<ApiFault>(() => lab.Runner.ExecuteAsync(lab.State, lab.StateFile, lab.ResultFile, TestContext.Current.CancellationToken))).Code);
        Assert.Equal(0, lab.Server.Completions); Assert.Equal("Canceled", lab.Server.Phase);
    }

    [Fact]
    public void ReceiptRejectsDifferentRequestOrEndpoint()
    {
        using var lab = new Lab();
        Assert.Throws<ApiFault>(() => Receipt.Open(lab.StateFile, "https://other.test/", lab.State.Request, 10));
        Assert.Throws<ApiFault>(() => Receipt.Open(lab.StateFile, lab.State.Endpoint, JsonSerializer.SerializeToElement(new { changed = true }), 10));
        Assert.Equal(lab.State.Proof, Receipt.Open(lab.StateFile, lab.State.Endpoint, lab.State.Request, 10).Proof);
    }

    [Theory]
    [InlineData("http://public.example/")]
    [InlineData("https://user:pass@example.com/")]
    [InlineData("https://example.com/?token=x")]
    [InlineData("https://example.com/#other")]
    public void EndpointRejectsInsecureOrCredentialBearingAddress(string endpoint) => Assert.Throws<ApiFault>(() => ApiClient.Endpoint(endpoint, false));

    [Fact]
    public void ConfigurationRejectsDuplicateAndUnknownFields()
    {
        using var lab = new Lab();
        RequestValidation.Validate(lab.State.Request);
        using var duplicate = JsonDocument.Parse(lab.State.Request.GetRawText().Replace("\"schemaVersion\":1", "\"schemaVersion\":1,\"schemaVersion\":1"));
        Assert.Throws<ApiFault>(() => RequestValidation.Validate(duplicate.RootElement));
        using var unknown = JsonDocument.Parse(lab.State.Request.GetRawText().Replace("\"schemaVersion\":1", "\"secret\":\"x\",\"schemaVersion\":1"));
        Assert.Throws<ApiFault>(() => RequestValidation.Validate(unknown.RootElement));
    }

    private sealed class Lab : IDisposable
    {
        internal readonly string DirectoryPath = Path.Combine(Path.GetTempPath(), "benchmark-ctl-" + Guid.NewGuid().ToString("N"));
        internal readonly FakeService Server;
        private readonly HttpClient client;
        internal Runner Runner { get; }
        internal Receipt State { get; }
        internal string StateFile => Path.Combine(DirectoryPath, "state.json");
        internal string ResultFile => Path.Combine(DirectoryPath, "result.json");
        internal Lab(bool lose = false)
        {
            Directory.CreateDirectory(DirectoryPath);
            var root = new DirectoryInfo(AppContext.BaseDirectory); while (root is not null && !File.Exists(Path.Combine(root.FullName, "CysharpActions.slnx"))) root = root.Parent;
            using var config = JsonDocument.Parse(File.ReadAllBytes(Path.Combine(root!.FullName, "contracts/benchmark/fixtures/unary.json")));
            var request = JsonSerializer.SerializeToElement(new { configuration = config.RootElement, configSource = new { commit = new string('b', 40), path = "benchmark/configs/unary.json" }, target = new { repository = "Cysharp/MagicOnion", commit = new string('a', 40) }, source = new { repository = "Cysharp/MagicOnion", workflowRunId = "1", runAttempt = 1, jobKey = "test" } });
            State = Receipt.Open(StateFile, "https://api.example/", request, 5);
            Server = new FakeService(lose); client = new HttpClient(Server);
            Runner = new(new ApiClient(client, new Uri(State.Endpoint), () => "test-credential"), TimeSpan.FromMilliseconds(10), TimeSpan.FromMilliseconds(20));
        }
        public void Dispose() { client.Dispose(); Directory.Delete(DirectoryPath, true); }
    }

    private sealed class FakeService(bool lose) : HttpMessageHandler
    {
        internal string Phase = "Queued";
        internal int Starts, Completions, Heartbeats;
        internal bool Hold, WrongResult;
        internal readonly List<string> Proofs = [];
        internal readonly List<string> SubmissionKeys = [];
        private bool lostSubmit, lostStart, lostComplete, resultReady;
        private int polls;
        private readonly object gate = new();
        private object Run() => new { runId = new string('1', 32), phase = Phase, leaseId = Phase == "Queued" ? null : new string('2', 32), configurationDigest = new string('3', 64) };
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
        {
            lock (gate)
            {
                Proofs.Add(request.Headers.GetValues("Run-Proof").Single());
                var path = request.RequestUri!.AbsolutePath;
                object result;
                if (path == "/v1/runs")
                {
                    SubmissionKeys.Add(request.Headers.GetValues("Idempotency-Key").Single());
                    if (lose && !lostSubmit) { lostSubmit = true; throw new HttpRequestException("private transport diagnostic"); }
                    result = Run();
                }
                else if (path.EndsWith("/heartbeat")) { Heartbeats++; result = Run(); }
                else if (path.EndsWith("/cancel")) { Phase = "Canceled"; result = Run(); }
                else if (path.EndsWith("/connection"))
                {
                    if (Hold) return Response(new { code = "LeaseConflict" }, 409);
                    result = new { runId = new string('1', 32), leaseId = new string('2', 32), mode = "service-managed" };
                }
                else if (path.EndsWith("/start"))
                {
                    if (Phase == "Preparing") { Starts++; Phase = "Running"; }
                    if (lose && !lostStart) { lostStart = true; throw new HttpRequestException("lost after apply"); }
                    result = Run();
                }
                else if (path.EndsWith("/complete"))
                {
                    if (Phase == "Collecting") { Completions++; Phase = "Succeeded"; }
                    if (lose && !lostComplete) { lostComplete = true; throw new HttpRequestException("lost after apply"); }
                    result = Run();
                }
                else if (path.EndsWith("/result"))
                {
                    if (!resultReady) { resultReady = true; return Response(new { code = "ResultNotSaved" }, 409); }
                    result = new { runId = new string(WrongResult ? '9' : '1', 32), targetCommit = new string('a', 40), configurationDigest = new string('3', 64), digest = new string('4', 64), privateUrl = "private", measurements = new[] { new { requestsPerSecond = 100, meanLatencyMs = 1, p99LatencyMs = 2, maxCpuPercent = 80, maxMemoryMb = 100, privateLog = "private" } } };
                }
                else { polls++; if (Phase == "Queued") Phase = "Preparing"; else if (Phase == "Running" && polls > 2) Phase = "Collecting"; result = Run(); }
                return Response(result);
            }
        }
        private static Task<HttpResponseMessage> Response(object value, int status = 200) => Task.FromResult(new HttpResponseMessage((HttpStatusCode)status) { Content = new StringContent(JsonSerializer.Serialize(value, Receipt.Json), Encoding.UTF8, "application/json") });
    }
}
