using System.Text.Json;

namespace BenchmarkCtl;

internal sealed class Runner(ApiClient api, TimeSpan poll, TimeSpan heartbeat)
{
    internal async Task<JsonElement> ExecuteAsync(Receipt state, string stateFile, string resultFile, CancellationToken ct)
    {
        using var lifetime = CancellationTokenSource.CreateLinkedTokenSource(ct);
        var remaining = state.Deadline - DateTimeOffset.UtcNow;
        if (remaining <= TimeSpan.Zero) throw new ApiFault("DeadlineExpired");
        lifetime.CancelAfter(remaining);
        Task? heartbeats = null;
        try
        {
            var run = await api.SendAsync("runs", state.Proof, state.RequestKey, state.Request, lifetime.Token);
            Update(state, run); state.Save(stateFile);
            heartbeats = HeartbeatAsync(state, lifetime);
            string? lastPhase = null;
            while (true)
            {
                lifetime.Token.ThrowIfCancellationRequested();
                Update(state, run); state.Save(stateFile);
                var phase = run.GetProperty("phase").GetString();
                if (phase != lastPhase) Console.Error.WriteLine("Benchmark phase: " + phase);
                lastPhase = phase;
                if (phase is "Failed" or "Canceled" or "Lost") throw new ApiFault("Run" + phase);
                if (phase == "Preparing")
                {
                    try
                    {
                        var connection = await api.SendAsync("runs/" + state.RunId + "/connection", state.Proof, null, new { leaseId = state.LeaseId }, lifetime.Token);
                        if (connection.GetProperty("mode").GetString() != "service-managed" || connection.GetProperty("runId").GetString() != state.RunId
                            || connection.GetProperty("leaseId").GetString() != state.LeaseId) throw new ApiFault("InvalidConnection");
                        run = await CommandAsync(state, "start", lifetime.Token); continue;
                    }
                    catch (ApiFault e) when (e.Status == 409 && e.Code == "LeaseConflict") { }
                }
                if (phase is "Collecting" or "Succeeded")
                {
                    try
                    {
                        var result = await api.SendAsync("runs/" + state.RunId + "/result", state.Proof, null, null, lifetime.Token);
                        var projection = Result(state, result);
                        // Save before completion; never publish internal service fields or diagnostic text.
                        var temporary = resultFile + ".tmp";
                        await File.WriteAllBytesAsync(temporary, JsonSerializer.SerializeToUtf8Bytes(projection, Receipt.Json), lifetime.Token);
                        File.Move(temporary, resultFile, true);
                        if (phase != "Succeeded")
                        {
                            var completed = await CommandAsync(state, "complete", lifetime.Token);
                            if (completed.GetProperty("phase").GetString() != "Succeeded") throw new ApiFault("CompletionNotConfirmed");
                        }
                        return projection;
                    }
                    catch (ApiFault e) when (e.Status == 409 && e.Code == "ResultNotSaved" && phase != "Succeeded") { }
                }
                await Task.Delay(poll, lifetime.Token);
                run = await api.SendAsync("runs/" + state.RunId, state.Proof, null, null, lifetime.Token);
            }
        }
        catch
        {
            using var cleanup = new CancellationTokenSource(TimeSpan.FromSeconds(5));
            try { await CancelAsync(state, stateFile, cleanup.Token); } catch { Console.Error.WriteLine("Cancellation not confirmed; service deadlines remain responsible for recovery."); }
            throw;
        }
        finally
        {
            lifetime.Cancel();
            if (heartbeats is not null) try { await heartbeats; } catch (OperationCanceledException) { }
        }
    }
    internal async Task CancelAsync(Receipt state, string stateFile, CancellationToken ct)
    {
        if (state.RunId is null)
        {
            // Replay exactly the original intent to recover an accepted-but-lost submit response.
            Update(state, await api.SendAsync("runs", state.Proof, state.RequestKey, state.Request, ct)); state.Save(stateFile);
        }
        await CommandAsync(state, "cancel", ct);
    }
    private Task<JsonElement> CommandAsync(Receipt state, string command, CancellationToken ct) => api.SendAsync("runs/" + state.RunId + "/" + command,
        state.Proof, state.RequestKey + "-" + command, command == "cancel" ? new { } : command == "complete" ? (object)new { leaseId = state.LeaseId, success = true } : new { leaseId = state.LeaseId }, ct);
    private async Task HeartbeatAsync(Receipt state, CancellationTokenSource lifetime)
    {
        try
        {
            while (!lifetime.IsCancellationRequested)
            {
                await api.SendAsync("runs/" + state.RunId + "/heartbeat", state.Proof, null, new { }, lifetime.Token);
                await Task.Delay(heartbeat, lifetime.Token);
            }
        }
        catch (ApiFault error) when (error.Status == 409 && error.Code == "RunExpired") { /* Polling observes the terminal state. */ }
        catch (Exception) { lifetime.Cancel(); }
    }
    private static void Update(Receipt state, JsonElement run)
    {
        var id = run.GetProperty("runId").GetString(); var digest = run.GetProperty("configurationDigest").GetString();
        var phase = run.GetProperty("phase").GetString(); var lease = run.GetProperty("leaseId").GetString();
        if (!Receipt.Hex(id, 32) || !Receipt.Hex(digest, 64) || lease is not null && !Receipt.Hex(lease, 32)
            || state.RunId is not null && state.RunId != id || state.ConfigurationDigest is not null && state.ConfigurationDigest != digest
            || state.LeaseId is not null && state.LeaseId != lease
            || phase is not ("Queued" or "Preparing" or "Running" or "Collecting" or "Succeeded" or "Failed" or "Canceled" or "Lost")) throw new ApiFault("InvalidRunResponse");
        state.RunId = id; state.LeaseId = lease; state.ConfigurationDigest = digest;
    }
    private static JsonElement Result(Receipt state, JsonElement value)
    {
        if (value.GetProperty("runId").GetString() != state.RunId || value.GetProperty("configurationDigest").GetString() != state.ConfigurationDigest
            || value.GetProperty("targetCommit").GetString() != state.Request.GetProperty("target").GetProperty("commit").GetString()
            || !Receipt.Hex(value.GetProperty("digest").GetString(), 64)) throw new ApiFault("InvalidResult");
        var measurements = value.GetProperty("measurements").EnumerateArray().Select(x => new ResultRound(
            Number(x, "requestsPerSecond"), Number(x, "meanLatencyMs"), Number(x, "p99LatencyMs"),
            Number(x, "maxCpuPercent"), Number(x, "maxMemoryMb"), ServerMeasurement(x), BroadcastMeasurement(x))).ToArray();
        if (measurements.Length is < 1 or > 5) throw new ApiFault("InvalidResult");
        return JsonSerializer.SerializeToElement(new
        {
            runId = state.RunId,
            targetCommit = value.GetProperty("targetCommit").GetString(),
            configurationDigest = state.ConfigurationDigest,
            digest = value.GetProperty("digest").GetString(),
            measurements
        }, Receipt.Json);
    }
    private sealed record ResultRound(double RequestsPerSecond, double MeanLatencyMs, double P99LatencyMs,
        double MaxCpuPercent, double MaxMemoryMb, object? Server,
        [property: System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
        object? Broadcast);

    private static object? BroadcastMeasurement(JsonElement row)
    {
        if (!row.TryGetProperty("broadcast", out var counts) || counts.ValueKind == JsonValueKind.Null) return null;
        var messages = counts.GetProperty("serverMessages").GetInt64();
        var sends = counts.GetProperty("serverEstimatedSends").GetInt64();
        var received = counts.GetProperty("clientReceived").GetInt64();
        if (messages <= 0 || sends < messages || sends > 999_999_999_999 || received is <= 0 or > 999_999_999_999)
            throw new ApiFault("InvalidResult");
        return new { serverMessages = messages, serverEstimatedSends = sends, clientReceived = received };
    }

    private static object? ServerMeasurement(JsonElement row)
    {
        if (!row.TryGetProperty("server", out var server) || server.ValueKind == JsonValueKind.Null) return null;
        var elapsedSeconds = Number(server, "elapsedSeconds");
        var samples = server.GetProperty("samples").GetInt32();
        var maxCpuPercent = Number(server, "maxCpuPercent");
        var avgCpuPercent = Number(server, "avgCpuPercent");
        var maxMemoryMb = Number(server, "maxMemoryMb");
        var avgMemoryMb = Number(server, "avgMemoryMb");
        if (elapsedSeconds is <= 0 or > 1800 || samples is < 2 or > 20000
            || maxCpuPercent > 1e6 || avgCpuPercent > maxCpuPercent
            || maxMemoryMb > 1e9 || avgMemoryMb <= 0 || avgMemoryMb > maxMemoryMb)
            throw new ApiFault("InvalidResult");
        return new { elapsedSeconds, samples, maxCpuPercent, avgCpuPercent, maxMemoryMb, avgMemoryMb };
    }
    private static double Number(JsonElement value, string name)
    { var number = value.GetProperty(name).GetDouble(); return double.IsFinite(number) && number >= 0 && number <= 1e12 ? number : throw new ApiFault("InvalidResult"); }
}
