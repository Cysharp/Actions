using System.Net.Http.Headers;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace BenchmarkCtl;

internal sealed class ArtifactPublication(HttpClient client, Uri endpoint, bool local)
{
    internal async Task PublishAsync(string work, RuntimePin runtime, string runtimeId, string commit, string variant,
        Func<CancellationToken, Task<string>> getToken, CancellationToken ct)
    {
        if (runtimeId.Length is < 1 or > 80 ||
            !runtimeId.All(character => char.IsAsciiLetterOrDigit(character) || character is '-' or '_'))
            throw new ApiFault("InvalidRuntimeId");
        var (manifest, buildDate) = await ArtifactPackage.ValidateAsync(work, runtime, commit, variant, ct);
        var bearer = await getToken(ct);
        if (bearer.Length is < 1 or > 16384 || bearer.Any(character => character < 33 || character > 126))
            throw new ApiFault("InvalidCredential");

        foreach (var artifact in new[] { manifest.Server, manifest.Client })
            await SendAsync("artifact-content/" + artifact.Sha256, bearer,
                async cancellationToken => new StreamContent(await ArtifactPackage.OpenVerifiedAsync(work, artifact.Sha256, cancellationToken))
                {
                    Headers = { ContentType = new("application/octet-stream") }
                }, ct);

        var input = new PublicationInput("Cysharp/MagicOnion", commit, runtimeId, runtime,
            manifest.Server.Sha256, manifest.Client.Sha256, buildDate, variant == "repository" ? null : variant);
        var bytes = JsonSerializer.SerializeToUtf8Bytes(input, Receipt.Json);
        var result = await SendAsync("publications", bearer, _ => Task.FromResult<HttpContent>(new ByteArrayContent(bytes)
        {
            Headers = { ContentType = new("application/json") }
        }), ct);
        var acknowledgedVariant = result.TryGetProperty("buildVariant", out var responseVariant) && responseVariant.ValueKind != JsonValueKind.Null
            ? responseVariant.GetString() : "repository";
        if (result.GetProperty("commit").GetString() != commit || acknowledgedVariant != variant)
            throw new ApiFault("PublicationAcknowledgementMismatch");
    }

    private async Task<JsonElement> SendAsync(string route, string bearer, Func<CancellationToken, Task<HttpContent>> content, CancellationToken ct)
    {
        for (var attempt = 0; ; attempt++)
        {
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
            timeout.CancelAfter(TimeSpan.FromSeconds(120));
            try
            {
                using var request = new HttpRequestMessage(HttpMethod.Post, new Uri(endpoint, "v1/" + route));
                request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearer);
                if (local)
                {
                    request.Headers.Add("X-Local-Simulation", "1");
                    request.Headers.Add("Origin", endpoint.GetLeftPart(UriPartial.Authority));
                }
                request.Content = await content(timeout.Token);
                using var response = await client.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, timeout.Token);
                var status = (int)response.StatusCode;
                if (response.IsSuccessStatusCode) return await ReadJsonAsync(response, timeout.Token);
                if (status < 500 || attempt == 2) throw new ApiFault("PublicationHttpRejected", status);
            }
            catch (Exception error) when (!ct.IsCancellationRequested &&
                                          error is HttpRequestException or IOException or OperationCanceledException)
            {
                if (attempt == 2) throw new ApiFault("PublicationTransportFailure");
            }
            // Both API writes are idempotent for the same bytes. Reopen verified bytes per attempt.
            await Task.Delay(TimeSpan.FromSeconds(attempt + 1), ct);
        }
    }

    internal static async Task<JsonElement> ReadJsonAsync(HttpResponseMessage response, CancellationToken ct)
    {
        await using var stream = await response.Content.ReadAsStreamAsync(ct);
        var data = new byte[65537];
        var count = await stream.ReadAtLeastAsync(data, data.Length, false, ct);
        if (count == data.Length) throw new ApiFault("ResponseTooLarge");
        using var document = JsonDocument.Parse(data.AsMemory(0, count));
        return document.RootElement.Clone();
    }

    private sealed record PublicationInput(string Repository, string Commit, string Runtime, RuntimePin RuntimeArchive,
        string ServerSha256, string ClientSha256,
        [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? BuildDate,
        [property: JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingNull)] string? BuildVariant);
}
