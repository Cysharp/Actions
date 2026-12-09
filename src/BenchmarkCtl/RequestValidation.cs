using System.Text.Json;

namespace BenchmarkCtl;

internal static class RequestValidation
{
    internal static void Validate(JsonElement root)
    {
        Unique(root);
        Shape(root, "configuration", "configSource", "target", "source");
        var target = root.GetProperty("target");
        if (target.TryGetProperty("branch", out var branch))
        {
            Shape(target, "repository", "commit", "branch");
            if (branch.GetString() is not { Length: >= 1 and <= 100 } text || !char.IsAsciiLetterOrDigit(text[0])
                || text.Any(c => !char.IsAsciiLetterOrDigit(c) && c is not ('.' or '_' or '/' or '-'))
                || text.Contains("..") || text.Contains("//") || text.EndsWith('/') || text.EndsWith('.'))
                throw new ApiFault("InvalidTarget");
        }
        else Shape(target, "repository", "commit");
        if (target.GetProperty("repository").GetString() != "Cysharp/MagicOnion" || !Receipt.Hex(target.GetProperty("commit").GetString(), 40)) throw new ApiFault("InvalidTarget");
        var config = root.GetProperty("configSource"); Shape(config, "commit", "path");
        if (!Receipt.Hex(config.GetProperty("commit").GetString(), 40) || config.GetProperty("path").GetString() is not { Length: > 0 and < 256 } path
            || !path.StartsWith("benchmark/configs/", StringComparison.Ordinal) || path.Contains("..") || path.Contains('\\') || !path.EndsWith(".json", StringComparison.Ordinal)) throw new ApiFault("InvalidConfigurationSource");
        var source = root.GetProperty("source"); Shape(source, "repository", "workflowRunId", "runAttempt", "jobKey");
        if (source.GetProperty("repository").GetString() is not ("Cysharp/MagicOnion" or "Cysharp/Actions")
            || source.GetProperty("runAttempt").GetInt32() < 1 || source.GetProperty("workflowRunId").GetString() is not { Length: > 0 and <= 32 } runId || !runId.All(char.IsAsciiDigit)
            || source.GetProperty("jobKey").GetString() is not { Length: > 0 and <= 128 }) throw new ApiFault("InvalidSource");
        var configuration = root.GetProperty("configuration"); Shape(configuration, "schemaVersion", "name", "environment", "build", "benchmark", "execution");
        if (configuration.GetProperty("schemaVersion").GetInt32() != 1) throw new ApiFault("InvalidConfiguration");
        var environment = configuration.GetProperty("environment"); Shape(environment, "region", "server", "client", "image", "runtime");
        Shape(environment.GetProperty("server"), "vmSize"); Shape(environment.GetProperty("client"), "vmSize");
        var build = configuration.GetProperty("build"); Shape(build, "server", "client");
        foreach (var role in new[] { "server", "client" }) { var item = build.GetProperty(role); Shape(item, item.GetProperty("source").GetString() == "nuget" ? ["source", "version"] : ["source"]); }
        Shape(configuration.GetProperty("benchmark"), "scenario", "serialization", "protocol", "streams", "channels", "warmupSeconds", "measurementSeconds", "iterations");
        Shape(configuration.GetProperty("execution"), "maxRunMinutes");
    }
    private static void Shape(JsonElement value, params string[] keys)
    { if (value.ValueKind != JsonValueKind.Object || !value.EnumerateObject().Select(x => x.Name).Order(StringComparer.Ordinal).SequenceEqual(keys.Order(StringComparer.Ordinal))) throw new ApiFault("InvalidRequest"); }
    private static void Unique(JsonElement value)
    {
        if (value.ValueKind == JsonValueKind.Object)
        { var names = new HashSet<string>(StringComparer.Ordinal); foreach (var property in value.EnumerateObject()) { if (!names.Add(property.Name)) throw new ApiFault("DuplicateProperty"); Unique(property.Value); } }
        else if (value.ValueKind == JsonValueKind.Array) { foreach (var item in value.EnumerateArray()) Unique(item); }
        else if (value.ValueKind == JsonValueKind.Null) throw new ApiFault("NullProperty");
    }
}
