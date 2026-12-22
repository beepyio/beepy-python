# Security policy

## Supported versions

There is no release yet. After the first one, security fixes are released for the latest version. Until 1.0, only the newest
minor version receives fixes, so please upgrade before reporting.

## Reporting a vulnerability

Please do not report security problems in public issues, discussions or pull requests.

Report them by e-mail to [security@beepy.io](mailto:security@beepy.io). A useful report includes:

- the version of the Beepy SDK for Python,
- the steps or a proof of concept that shows the problem,
- what an attacker could do with it.

We confirm that we received your report within 3 working days, keep you informed while we work on a fix, and publish a security
advisory when the fix is released. Tell us if you would like to be credited in it.

## Scope

In scope: the code in this repository. Problems in the Beepy service itself (the API, the web dashboard, the mobile app) are
welcome at the same address; if you are not sure where a problem is, report it anyway.

Out of scope: reports from automated scanners without a working proof, missing hardening that has no security impact, and
anything that needs a compromised computer or an already leaked API key.

## Safe harbor

We will not take legal action against research done in good faith under this policy: you test only against your own account and
workspace, do not access, change or delete other people's data, do not disrupt the service (no denial of service, no spam), and
give us a reasonable time to fix a problem before you disclose it.

## If an API key leaked

Revoke the key in the Beepy web dashboard right away and make a new one.
