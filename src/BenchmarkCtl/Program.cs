using System.Runtime.InteropServices;
using System.Text.Json;
using BenchmarkCtl;

try
{
    if (args.Length == 0 || args.Contains("--help"))
    {
        Console.WriteLine("BenchmarkCtl run|cancel --request FILE --endpoint HTTPS_URL --token-file FILE --state PRIVATE_FILE --result FILE [--timeout-minutes 110] [--allow-local]");
        Console.WriteLine("BenchmarkCtl pack --source DIR --work DIR --runtime-file FILE --target-commit SHA [--build-variant repository]");
        Console.WriteLine("BenchmarkCtl publish --work DIR --runtime-file FILE --runtime-id ID --target-commit SHA --endpoint HTTPS_URL [--build-variant repository] [--token-file FILE] [--allow-local]");
        return 0;
    }
    var command = args[0];
    string[] supportedOptions = command switch
    {
        "run" or "cancel" => ["--request", "--endpoint", "--token-file", "--state", "--result", "--timeout-minutes", "--allow-local"],
        "pack" => ["--source", "--work", "--runtime-file", "--target-commit", "--build-variant"],
        "publish" => ["--work", "--runtime-file", "--runtime-id", "--target-commit", "--endpoint", "--build-variant", "--token-file", "--allow-local"],
        _ => throw new ApiFault("InvalidCommand")
    };
    var options = new Dictionary<string, string>(StringComparer.Ordinal);
    for (var i = 1; i < args.Length; i++)
    {
        var key = args[i];
        if (!supportedOptions.Contains(key)) throw new ApiFault("InvalidArgument");
        if (key == "--allow-local") { options.Add(key, "true"); continue; }
        if (i + 1 == args.Length) throw new ApiFault("InvalidArgument");
        options.Add(key, args[++i]);
    }
    using var canceled = new CancellationTokenSource();
    Console.CancelKeyPress += (_, e) => { e.Cancel = true; canceled.Cancel(); };
    using var signal = OperatingSystem.IsWindows() ? null : PosixSignalRegistration.Create(PosixSignal.SIGTERM, context => { context.Cancel = true; canceled.Cancel(); });
    if (command is "pack" or "publish")
    {
        var runtime = ArtifactPackage.ReadRuntime(options["--runtime-file"]);
        var commit = options["--target-commit"];
        var variant = options.GetValueOrDefault("--build-variant", "repository");
        if (command == "pack")
        {
            await ArtifactPackage.PackAsync(options["--source"], options["--work"], runtime, commit, variant, canceled.Token);
            Console.WriteLine("Packaged commit " + commit);
            return 0;
        }
        var allowLocal = options.ContainsKey("--allow-local");
        var publisherEndpoint = ApiClient.Endpoint(options["--endpoint"], allowLocal);
        using var publisherHttp = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseCookies = false })
        { Timeout = Timeout.InfiniteTimeSpan };
        var publisher = new ArtifactPublication(publisherHttp, publisherEndpoint, allowLocal);
        await publisher.PublishAsync(options["--work"], runtime, options["--runtime-id"], commit, variant,
            ct => options.TryGetValue("--token-file", out var tokenFile) ? ReadPublisherTokenAsync(tokenFile, ct)
                : PublisherCredential.FromGitHubAsync(publisherHttp, Environment.GetEnvironmentVariable, ct), canceled.Token);
        Console.WriteLine("Publication accepted for commit " + commit);
        return 0;
    }
    var local = options.ContainsKey("--allow-local");
    var endpoint = ApiClient.Endpoint(options["--endpoint"], local);
    var requestPath = options["--request"];
    if (new FileInfo(requestPath).Length is <= 0 or > 32768) throw new ApiFault("InvalidRequest");
    using var document = JsonDocument.Parse(File.ReadAllBytes(requestPath));
    RequestValidation.Validate(document.RootElement);
    var timeout = int.Parse(options.GetValueOrDefault("--timeout-minutes", "110"));
    if (timeout is < 1 or > 120) throw new ApiFault("InvalidTimeout");
    var stateFile = Path.GetFullPath(options["--state"]);
    var resultFile = Path.GetFullPath(options["--result"]);
    if (new[] { Path.GetFullPath(requestPath), Path.GetFullPath(options["--token-file"]), stateFile, resultFile }.Distinct(StringComparer.OrdinalIgnoreCase).Count() != 4) throw new ApiFault("OverlappingFiles");
    if (command == "cancel" && !File.Exists(stateFile)) return 0;
    using var stateLock = new FileStream(stateFile + ".lock", FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
    var state = Receipt.Open(stateFile, endpoint.AbsoluteUri, document.RootElement.Clone(), timeout);
    using var http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = false, UseCookies = false }) { Timeout = TimeSpan.FromSeconds(20) };
    var api = new ApiClient(http, endpoint, () => File.ReadAllText(options["--token-file"]), local);
    var runner = new Runner(api, TimeSpan.FromSeconds(10), TimeSpan.FromSeconds(45));
    if (command == "cancel") { canceled.CancelAfter(TimeSpan.FromSeconds(5)); await runner.CancelAsync(state, stateFile, canceled.Token); Console.WriteLine("{\"cancellationAccepted\":true}"); }
    else { var result = await runner.ExecuteAsync(state, stateFile, resultFile, canceled.Token); Console.WriteLine(JsonSerializer.Serialize(new { runId = result.GetProperty("runId").GetString(), phase = "Succeeded" })); }
    return 0;
}
catch (Exception error) when (error is not OutOfMemoryException)
{
    var code = error is ApiFault fault ? fault.Code : error is OperationCanceledException ? "Interrupted" : "ClientFailure";
    var recovery = args.FirstOrDefault() is "run" or "cancel" ? " Private receipt may be used to resume or cancel." : "";
    Console.Error.WriteLine("BenchmarkCtl: " + code + "." + recovery);
    return error is OperationCanceledException ? 130 : 1;
}

static async Task<string> ReadPublisherTokenAsync(string path, CancellationToken ct)
{
    if (new FileInfo(path).Length is < 1 or > 16384) throw new ApiFault("InvalidCredential");
    return (await File.ReadAllTextAsync(path, ct)).Trim();
}
