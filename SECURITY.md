# Security policy

Synapse is a demo platform that runs on one machine. It is not hardened for production or for untrusted networks.

## Report a vulnerability

Do not open a public issue. Report it privately to `SECURITY_CONTACT`, or through GitHub's private vulnerability reporting on this repository if it is turned on.

Include the affected file or route, steps to reproduce and the impact you expect.

## Scope

- In scope: code in this repository and the configs it ships under `deploy/`.
- Out of scope: third-party images, models and forks (see [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)). Report those upstream.

Security checks the project runs are listed in [docs/4-security-checks.md](docs/4-security-checks.md).
