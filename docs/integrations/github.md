# GitHub

* **API:** REST v3 (`X-GitHub-Api-Version: 2022-11-28`), reads only:
  `GET /repos/{o}/{r}/pulls/{n}`, `GET /repos/{o}/{r}/commits/{sha}`,
  `GET /repos/{o}/{r}/commits/{sha}/check-runs`.
* **Credential:** a fine-grained token with read-only Pull requests, Contents and Checks on the
  relevant repositories.
* **Correlation:** the PR body contains exactly one line `BaseCognition-Task: <task key>`, or the
  head branch ends with `/<task key>`.
* **Exact SHA:** checks and test reports are read for the PR head SHA as reported by GitHub, never
  the SHA the agent claims (evidence chaining). Green results on other commits are ignored.
* **Protected tests:** `github.regression_tests_passed` reads JUnit reports from the `ci`
  provider's protected artifact directory. The reports must declare `commit_sha`, and the
  required test list lives in the connection config, not the repository.

```yaml
connections:
  - {connection_id: github_read, provider_id: github, base_url: https://api.github.com,
     secret: env:GITHUB_READ_TOKEN, allowed_hosts: [api.github.com],
     allowed_operations: [get_pull_request, get_commit, list_check_runs]}
  - connection_id: ci_artifacts
    provider_id: ci
    allowed_operations: [read_test_report]
    options:
      artifact_root: /srv/protected-ci-artifacts     # written by trusted CI only
      suites: {regression: {required_tests: ["tests.test_regression::test_divide_by_zero"]}}
```

**Limitations:** 404 is never treated as absence (token visibility). PR existence and green checks
do not prove a bug is fixed. A merge is not a deployment.
