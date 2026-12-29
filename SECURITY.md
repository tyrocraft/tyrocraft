# Security Policy

How to report a vulnerability, and which versions get fixes.

## Reporting a vulnerability

[Report it privately on GitHub](https://github.com/tyrocraft/tyrocraft/security/advisories/new), not in an issue or a pull request. Say which version you use, what an attacker can do and how to reproduce it.

We answer in the report, keep you informed there while we work on a fix, and publish an advisory with the fixed version. It names you, if you like.

## Supported versions

Before 1.0, only the latest release gets fixes.

## What is not a vulnerability

These are known, and documented with how to deal with them:

- **Whoever can read a project's files has full access.** Commands, workers and Python code don't [log in](docs/guide/access.md); nor does anybody with `--no-login`. A way around the login, a role or a token's limit is a vulnerability.
- **Workflows, tools and MCP servers do what their author wrote.** Only use those you trust. A tool call that gets around a required [approval](docs/guide/mcp.md) is a vulnerability.
- **Models can be wrong or be misled by their input.** Let a [person decide](docs/guide/human-in-the-loop.md) where that would do harm.

## Verifying a release

Releases after 0.1.0 are published to PyPI with [attestations](https://docs.pypi.org/attestations/): the page of each file there names the repository, the workflow and the commit that it was built from.
