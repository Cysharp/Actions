using System.Security.Cryptography;
using System.Text.Json;

namespace BenchmarkCtl;

internal sealed record Receipt(string Endpoint, string RequestKey, string Proof, JsonElement Request)
{
    internal static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    public string? RunId { get; set; }
    public string? LeaseId { get; set; }
    public string? ConfigurationDigest { get; set; }
    public DateTimeOffset Deadline { get; init; }
    internal static string Hash(byte[] bytes) => Convert.ToHexStringLower(SHA256.HashData(bytes));
    internal static bool Hex(string? value, int size) => value?.Length == size && value.All(char.IsAsciiHexDigitLower);
    internal void Save(string path, bool create = false)
    {
        var temporary = create ? path : path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        var options = new FileStreamOptions { Mode = FileMode.CreateNew, Access = FileAccess.Write };
        if (!OperatingSystem.IsWindows()) options.UnixCreateMode = UnixFileMode.UserRead | UnixFileMode.UserWrite;
        using (var file = new FileStream(temporary, options))
        { JsonSerializer.Serialize(file, this, Json); file.Flush(true); }
        if (!create) File.Move(temporary, path, true);
    }
    internal static Receipt Open(string path, string endpoint, JsonElement request, int timeoutMinutes)
    {
        if (File.Exists(path))
        {
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0 || new FileInfo(path).Length > 65536) throw new ApiFault("InvalidReceipt");
            var saved = JsonSerializer.Deserialize<Receipt>(File.ReadAllBytes(path), Json) ?? throw new ApiFault("InvalidReceipt");
            if (saved.Endpoint != endpoint || Hash(JsonSerializer.SerializeToUtf8Bytes(saved.Request)) != Hash(JsonSerializer.SerializeToUtf8Bytes(request)) || saved.Proof.Length != 43 || !saved.Proof.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_')
                || !Hex(saved.RequestKey, 64) || saved.RunId is not null && !Hex(saved.RunId, 32)) throw new ApiFault("ReceiptMismatch");
            return saved;
        }
        var state = new Receipt(endpoint, Hash(JsonSerializer.SerializeToUtf8Bytes(request)), Convert.ToBase64String(RandomNumberGenerator.GetBytes(32)).TrimEnd('=').Replace('+', '-').Replace('/', '_'), request)
        { Deadline = DateTimeOffset.UtcNow.AddMinutes(timeoutMinutes) };
        state.Save(path, true); return state;
    }
}
