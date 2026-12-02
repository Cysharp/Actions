using System.Net;
using System.Net.Http.Headers;
using System.Text.Json;

namespace BenchmarkCtl;

internal sealed class ApiFault(string code, int status = 0) : Exception(code)
{
    internal string Code { get; } = code;
    internal int Status { get; } = status;
}

internal sealed class ApiClient(HttpClient client, Uri endpoint, Func<string> token, bool local = false)
{
    internal static Uri Endpoint(string value, bool local)
    {
        var uri = new Uri(value.TrimEnd('/') + "/", UriKind.Absolute);
        if (!(uri.Scheme == "https" || local && uri.Scheme == "http" && uri.IsLoopback)
            || uri.UserInfo.Length != 0 || uri.Query.Length != 0 || uri.Fragment.Length != 0)
            throw new ApiFault("InvalidEndpoint");
        return uri;
    }

    internal async Task<JsonElement> SendAsync(string route, string proof, string? key, object? body, CancellationToken ct)
    {
        var bytes = body is null ? null : JsonSerializer.SerializeToUtf8Bytes(body, Receipt.Json);
        for (var attempt = 0; ; attempt++)
        {
            using var request = new HttpRequestMessage(body is null ? HttpMethod.Get : HttpMethod.Post, new Uri(endpoint, "v1/" + route));
            var bearer = token().Trim();
            if (bearer.Length is < 1 or > 16384 || bearer.Any(c => c < 33 || c > 126)) throw new ApiFault("InvalidCredential");
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearer);
            request.Headers.Add("Run-Proof", proof);
            if (key is not null) request.Headers.Add("Idempotency-Key", key);
            if (local) { request.Headers.Add("X-Local-Simulation", "1"); request.Headers.Add("Origin", endpoint.GetLeftPart(UriPartial.Authority)); }
            if (bytes is not null) request.Content = new ByteArrayContent(bytes) { Headers = { ContentType = new("application/json") } };
            try
            {
                using var response = await client.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, ct);
                await using var stream = await response.Content.ReadAsStreamAsync(ct);
                using var data = new MemoryStream();
                var buffer = new byte[4096];
                while (true)
                {
                    var count = await stream.ReadAsync(buffer, ct); if (count == 0) break;
                    if (data.Length + count > 65536) throw new ApiFault("ResponseTooLarge");
                    data.Write(buffer, 0, count);
                }
                if (!response.IsSuccessStatusCode)
                {
                    if (attempt < 2 && ((int)response.StatusCode >= 500 || response.StatusCode is HttpStatusCode.TooManyRequests or HttpStatusCode.RequestTimeout))
                    { await Task.Delay(TimeSpan.FromSeconds(attempt + 1), ct); continue; }
                    string code = "HttpRejected";
                    try { using var error = JsonDocument.Parse(data.ToArray()); var candidate = error.RootElement.GetProperty("code").GetString(); if (candidate is "LeaseConflict" or "StateConflict" or "ResultNotSaved" or "RunExpired" or "ExecutionNotCompleted" or "ArtifactNotPublished" or "ArtifactExpiring" or "Forbidden" or "Unauthenticated" or "IdempotencyConflict" or "InvalidRequest" or "UnsupportedConfiguration" or "CapacityUnavailable" or "ServiceUnavailable") code = candidate; }
                    catch (Exception e) when (e is JsonException or KeyNotFoundException or InvalidOperationException) { }
                    throw new ApiFault(code, (int)response.StatusCode);
                }
                using var document = JsonDocument.Parse(data.ToArray());
                return document.RootElement.Clone();
            }
            catch (Exception e) when (attempt < 2 && !ct.IsCancellationRequested && e is HttpRequestException or IOException or TaskCanceledException)
            { await Task.Delay(TimeSpan.FromSeconds(attempt + 1), ct); }
        }
    }
}
