# Security policy

**For demonstration only, not for production.** The demo runs on one computer, for a handful of devices. What it leaves out on purpose
is listed openly in [From demo to production](docs/production.md#7-missing-on-purpose); a gap that stands there is no secret.

## Reporting a vulnerability

Please report vulnerabilities privately, through GitHub's private vulnerability reporting: on the repository's **Security** tab,
choose **Report a vulnerability**. Don't open a public issue for one.

Say which commit is affected, how to reproduce it, and what an attacker gains. You'll get an answer within 14 days. Once a fix is in,
the advisory is published with credit to you, unless you'd rather not be named.

A fault in the client in the device belongs to
[lean-c-iot-client](https://github.com/mmikki/lean-c-iot-client/security). If you aren't sure which of the two it is, report it here.

## What is supported

Only the latest commit of the default branch. Fixes go there.

## The components it uses

The Python packages are fixed in [requirements.lock](requirements.lock), the client to one of its releases in
[device/Containerfile](device/Containerfile), and EMQX to a version in [compose.yaml](compose.yaml). The images of Python, Debian and
PostgreSQL are fixed to a major or minor version only, so an image pulled later can be a newer one. Dependabot
proposes updates to the GitHub Actions that the checks use.
