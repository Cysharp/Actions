using System.Runtime.InteropServices;
using System.Text.Json;
using BenchmarkCtl;

try
{
    if (args.Length == 0 || args.Contains("--help"))
    {
        Console.WriteLine("BenchmarkCtl run|cancel --request FILE --endpoint HTTPS_URL --token-file FILE --state PRIVATE_FILE --result FILE [--timeout-minutes 110] [--allow-local]");
        return 0;
    }
    var command = args[0];
    if (command is not ("run" or "cancel")) throw new ApiFault("InvalidCommand");
    var options = new Dictionary<string, string>(StringComparer.Ordinal);
    for (var i = 1; i < args.Length; i++)
    {
        var key = args[i];
        if (key == "--allow-local") { options.Add(key, "true"); continue; }
        if (key is not ("--request" or "--endpoint" or "--token-file" or "--state" or "--result" or "--timeout-minutes") || i + 1 == args.Length) throw new ApiFault("InvalidArgument");
        options.Add(key, args[++i]);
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
    using var canceled = new CancellationTokenSource();
    Console.CancelKeyPress += (_, e) => { e.Cancel = true; canceled.Cancel(); };
    using var signal = OperatingSystem.IsWindows() ? null : PosixSignalRegistration.Create(PosixSignal.SIGTERM, context => { context.Cancel = true; canceled.Cancel(); });
    if (command == "cancel") { canceled.CancelAfter(TimeSpan.FromSeconds(5)); await runner.CancelAsync(state, stateFile, canceled.Token); Console.WriteLine("{\"cancellationAccepted\":true}"); }
    else { var result = await runner.ExecuteAsync(state, stateFile, resultFile, canceled.Token); Console.WriteLine(JsonSerializer.Serialize(new { runId = result.GetProperty("runId").GetString(), phase = "Succeeded" })); }
    return 0;
}
catch (Exception error) when (error is not OutOfMemoryException)
{
    var code = error is ApiFault fault ? fault.Code : error is OperationCanceledException ? "Interrupted" : "ClientFailure";
    Console.Error.WriteLine("BenchmarkCtl: " + code + ". Private receipt may be used to resume or cancel.");
    return error is OperationCanceledException ? 130 : 1;
}
