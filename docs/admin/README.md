# Operating APME

These docs are for people **deploying and operating APME** — standing up the
Podman pod, bootc VM, or operator installation, configuring AI providers and
gateway policy, and troubleshooting the running stack.

## Contents

| Document | Description |
|----------|-------------|
| [DEPLOYMENT.md](DEPLOYMENT.md) | Podman pod, bootc VM, operator — setup and configuration |
| [ABBENAY_AI.md](ABBENAY_AI.md) | Abbenay AI provider configuration (OpenRouter, Anthropic, Vertex, Ollama) |
| [SAFE_GIT_FETCH.md](SAFE_GIT_FETCH.md) | Gateway Git fetch safeguards (tmpfs quotas, network policy) |
| [PODMAN_OPA_ISSUES.md](PODMAN_OPA_ISSUES.md) | Podman rootless troubleshooting for OPA |

## Related

- For day-to-day usage of a running deployment, see the
  [user docs](../user/README.md).
- To develop or test APME itself, see the
  [contributor docs](../contributor/README.md).
