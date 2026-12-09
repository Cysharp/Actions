using CysharpActions.Contexts;
using Zx;

using CysharpActions.Runtime;

namespace CysharpActions.Tests;

[Collection("Git environment")]
public class GitCommandTest
{
    [Theory]
    [InlineData("github-actions[bot]", true)]
    [InlineData("cysharp-github-actions-bot[bot]", true)]
    [InlineData("other-github-actions[bot]", false)]
    [InlineData("maintainer", false)]
    [InlineData(null, false)]
    public async Task DeleteBranchAsyncOnlyDeletesBranchesWithAnAllowedTipAuthor(string? author, bool shouldDelete)
    {
        const string repository = "owner/repository";
        const string branch = "test-release/1.2.3";
        const string deleteEndpoint = $"/repos/{repository}/git/refs/heads/{branch}";
        var authorJson = author is null ? "null" : $$"""{"login":"{{author}}"}""";
        var deleteCalls = 0;
        var command = new GitCommand(runProcess: (spec, _) =>
        {
            Assert.Equal("gh", spec.FileName);
            var endpoint = spec.Arguments[^1];
            if (endpoint == deleteEndpoint)
            {
                Assert.Equal(new[] { "api", "-X", "DELETE", deleteEndpoint }, spec.Arguments.ToArray());
                deleteCalls++;
                return Task.FromResult(new ProcessResult("", ""));
            }

            Assert.Equal(new[] { "api", endpoint }, spec.Arguments.ToArray());
            var response = endpoint switch
            {
                $"/repos/{repository}" => """{"default_branch":"main"}""",
                $"/repos/{repository}/branches" => $$"""[{"name":"{{branch}}"}]""",
                $"/repos/{repository}/branches/{branch}" => $$"""{"commit":{"author":{{authorJson}} } }""",
                _ => throw new InvalidOperationException($"Unexpected endpoint: {endpoint}"),
            };
            return Task.FromResult(new ProcessResult(response, ""));
        });

        var deleted = await command.DeleteBranchAsync(branch, new RepositoryContext(repository), TestContext.Current.CancellationToken);

        Assert.Equal(shouldDelete, deleted);
        Assert.Equal(shouldDelete ? 1 : 0, deleteCalls);
    }

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public async Task CommitAsyncCommitsOnlyExplicitPathsTest(bool dryRun)
    {
        var baseDirectory = Path.GetFullPath($".tests/{nameof(GitCommandTest)}/{nameof(CommitAsyncCommitsOnlyExplicitPathsTest)}/{dryRun}");
        const string targetPath = "target file.txt";
        const string unchangedPath = "unchanged.txt";
        const string unrelatedPath = "unrelated.txt";
        const string untrackedPath = "untracked.txt";
        var originalWorkingDirectory = Zx.Env.workingDirectory;
        try
        {
            Directory.CreateDirectory(baseDirectory);
            Zx.Env.workingDirectory = baseDirectory;

            await "git init -b main";
            await "git config user.email test@example.com";
            await "git config user.name Test";
            await "git config commit.gpgsign false";
            CreateFile(Path.Combine(baseDirectory, targetPath), "before");
            CreateFile(Path.Combine(baseDirectory, unchangedPath), "unchanged");
            CreateFile(Path.Combine(baseDirectory, unrelatedPath), "before");
            await "git add -- .";
            await "git commit -m initial";

            File.WriteAllText(Path.Combine(baseDirectory, targetPath), "after");
            File.WriteAllText(Path.Combine(baseDirectory, unrelatedPath), "after");
            File.WriteAllText(Path.Combine(baseDirectory, untrackedPath), "untracked");
            await $"git add -- {unrelatedPath}";

            var command = new GitCommand((_, _) => Task.CompletedTask);
            var result = await command.CommitAsync(
                dryRun,
                "1.0.0",
                [targetPath, unchangedPath],
                new WorkflowRunContext("https://github.com", "owner/repository", "1"),
                new GitHubCredentials("owner/repository", "token"),
                TestContext.Current.CancellationToken);

            Assert.True(result.commited);
            Assert.Equal(dryRun ? "test-release/1.0.0" : "", result.branchName);
            Assert.Equal(dryRun ? "true" : "false", result.isBranchCreated);
            Assert.Equal(targetPath, (await "git show --pretty=format: --name-only HEAD").Trim());
            Assert.Equal(unrelatedPath, (await "git diff --cached --name-only").Trim());
            Assert.Contains($"?? {untrackedPath}", await "git status --short", StringComparison.Ordinal);
        }
        finally
        {
            Zx.Env.workingDirectory = originalWorkingDirectory;
            SafeDeleteDirectory(baseDirectory);
        }
    }

}

[CollectionDefinition("Git environment", DisableParallelization = true)]
public sealed class GitEnvironmentCollection;
