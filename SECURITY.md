# Security and evaluation boundaries

Use synthetic data and trusted candidates on a single-user development machine. The local demo trusts loopback clients. Do not expose it through a tunnel or a reverse proxy. Set credentials explicitly on shared installations. Do not commit secrets, local databases, real observations, or private evaluation artifacts.

The web application is for examiners. Its exports contain privileged data. The candidate protocol accepts only the scoped public request. Keep agents, reference storage, signing keys, and the control plane on separate trust boundaries. The example subprocess controls are intended for cooperative code. An external sandbox with isolated identity, storage and default-deny networking is required for untrusted workloads.

The reference answers in this repository belong to disclosed synthetic development fixtures. Never use them as a private holdout. See the [operating guide](engineering/OPERATIONS.md) and [scope of independent checks](engineering/REVIEW.md).

Report sensitive issues privately to the maintainer or use GitHub private vulnerability reporting if enabled. Do not post credentials, private observations, or detailed exploitation material in public issues.
