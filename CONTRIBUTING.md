# Contributing

Thanks for helping to improve the Beepy SDK for Python. Larger changes are easier to agree on in an issue before a pull request.

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE) of this repository, and that you
follow the [Code of Conduct](CODE_OF_CONDUCT.md). Security problems go through the [security policy](SECURITY.md), never an issue.

## Code

- Every behavior change has a test.
- API keys are never printed, logged or written into tests and fixtures. Use made-up keys such as `bpy_test_example`.
- A new dependency needs a reason in the pull request: what it does, its license and its size. Fewer is better.

## Commits and pull requests

- Branch from `main`: `feat/<topic>` or `fix/<topic>`.
- Open a pull request against `main`. A maintainer reviews it. Pull requests are squash-merged.
- The pull request title becomes the commit on `main`, so it follows [Conventional Commits](https://www.conventionalcommits.org/):
  `feat: add a method`, `fix: keep the base URL path`, `docs: explain errors`.
- Releases are cut by the maintainers from `main`.
