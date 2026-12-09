using System.Net.Http.Headers;

namespace BenchmarkCtl;

internal static class PublisherCredential
{
    internal static async Task<string> FromGitHubAsync(HttpClient client, Func<string, string?> environment, CancellationToken ct)
    {
        var tenant = Identity("BENCHMARK_TENANT");
        var caller = Identity("BENCHMARK_CLIENT");
        var audience = Identity("BENCHMARK_AUDIENCE");
        if (!Uri.TryCreate(environment("ACTIONS_ID_TOKEN_REQUEST_URL"), UriKind.Absolute, out var endpoint)
            || endpoint.Scheme != "https" || !endpoint.Host.EndsWith(".actions.githubusercontent.com", StringComparison.OrdinalIgnoreCase)
            || !endpoint.IsDefaultPort || endpoint.UserInfo.Length != 0 || endpoint.Fragment.Length != 0)
            throw new ApiFault("InvalidOidcEndpoint");

        var query = endpoint.Query.TrimStart('?').Split('&', StringSplitOptions.RemoveEmptyEntries)
            .Where(part => !string.Equals(Uri.UnescapeDataString(part.Split('=', 2)[0]), "audience", StringComparison.OrdinalIgnoreCase));
        var address = new UriBuilder(endpoint)
        {
            Query = string.Join('&', query.Append("audience=" + Uri.EscapeDataString("api://AzureADTokenExchange")))
        }.Uri;
        var githubToken = environment("ACTIONS_ID_TOKEN_REQUEST_TOKEN");
        if (string.IsNullOrWhiteSpace(githubToken)) throw new ApiFault("InvalidCredential");
        using var request = new HttpRequestMessage(HttpMethod.Get, address);
        request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", githubToken);
        var assertion = (await SendAsync(client, request, ct)).GetProperty("value").GetString() ?? throw new ApiFault("InvalidCredential");

        using var exchange = new HttpRequestMessage(HttpMethod.Post, $"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token")
        {
            Content = new FormUrlEncodedContent(new Dictionary<string, string>
            {
                ["client_id"] = caller,
                ["scope"] = audience + "/.default",
                ["grant_type"] = "client_credentials",
                ["client_assertion_type"] = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                ["client_assertion"] = assertion
            })
        };
        return (await SendAsync(client, exchange, ct)).GetProperty("access_token").GetString() ?? throw new ApiFault("InvalidCredential");

        string Identity(string key) => Guid.TryParseExact(environment(key), "D", out var value) && value != Guid.Empty
            ? value.ToString("D") : throw new ApiFault("InvalidOidcIdentity");
    }

    private static async Task<System.Text.Json.JsonElement> SendAsync(HttpClient client, HttpRequestMessage request, CancellationToken ct)
    {
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
        timeout.CancelAfter(TimeSpan.FromSeconds(15));
        using var response = await client.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, timeout.Token);
        if (!response.IsSuccessStatusCode) throw new ApiFault("CredentialExchangeRejected", (int)response.StatusCode);
        return await ArtifactPublication.ReadJsonAsync(response, timeout.Token);
    }
}
