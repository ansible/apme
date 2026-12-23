# ADR-081: TLS for credential-bearing gRPC hops

## Status

Implemented

## Date

2026-12-22

## Context

Galaxy server API tokens and SCM credentials cross the Gateway-to-Engine
FixSession channel (issue #509). That channel is opened with
`grpc.aio.insecure_channel`, so on any deployment where the Gateway and the
Engine are not confined to the same loopback network, an attacker positioned
on the network path can read those credentials (CWE-319) or tamper with scan
content in transit. The same hop carries the CLI's `check`/`remediate`
sessions and the engine health/model probes that must keep working once
transport security is enabled.

ADR-045 delegated this control to a follow-up; ADR-001 mandates gRPC between
services but is silent on transport security. The reference deployment
(ADR-004) keeps all services in one Podman pod where the hop never leaves
loopback, so a hard requirement would break the single-node default for no
security gain. The Reporting sink transport is governed separately
(ADR-020, issue #532) and validator channels are engine-internal and carry
no credentials, so neither is in scope here.

## Decision

The Engine's FixSession server supports opt-in TLS and mutual TLS, and every
client of that server honors the same policy:

- Server: `APME_ENGINE_TLS_CERT_FILE` and `APME_ENGINE_TLS_KEY_FILE` (PEM
  pair) switch the engine bind to `add_secure_port`. Setting
  `APME_ENGINE_TLS_CLIENT_CA_FILE` additionally requires clients to present a
  certificate signed by that CA (mutual TLS).
- Clients (Gateway `FixSession` drivers, AI-model probe, CLI discovery,
  engine health probes, Gateway `/health` engine probe):
  `APME_ENGINE_CLIENT_TLS_CA_FILE` pins the trust anchor; when unset, grpc
  falls back to its bundled default roots, which do not include private
  CAs — production deployments should set the CA file explicitly.
  `APME_ENGINE_CLIENT_TLS_CERT_FILE` +
  `APME_ENGINE_CLIENT_TLS_KEY_FILE` present a client certificate for
  mutual TLS. All of these open through
  `apme_engine.daemon.grpc_tls`, which selects a secure or insecure channel
  from the environment; a client configured for TLS against an
  insecure-serving Engine fails with `UNAVAILABLE` and a one-shot hint
  naming the server-side variables.
- Unix-socket targets never negotiate TLS: they are pod-local and carry no
  network exposure.
- With TLS unconfigured the engine logs a one-shot startup warning naming
  the enabling variables, so operators of non-loopback deployments see the
  exposure.

Validator channels, the Galaxy Proxy HTTP hop, and the Reporting sink keep
their existing transports. The Reporting sink's insecure gRPC transport is
tracked under the Gateway security umbrella #532, while outbound Galaxy
connection policy (including DNS rebinding and URL restrictions) is tracked
by #843.

## Threat model

- In scope: an attacker on the network path between Gateway and Engine
  (sniffing tokens — CWE-359; modifying scan requests or remediation
  content — CWE-319), and an unauthorized client invoking the Engine's
  FixSession to exfiltrate repository content handed to scans.
- TLS with CA verification removes the network-path attacker. Mutual TLS
  additionally authenticates callers to the Engine.
- Out of scope: compromise of an endpoint itself, PostgreSQL transport
  (already required to use `sslmode=verify-full` off-loopback), and the
  at-rest token encryption addressed by issue #628.

## Migration path

There is no zero-downtime ordering: a TLS client against an insecure
Engine (or the reverse) fails immediately with `UNAVAILABLE`. Treat
enabling TLS as a coordinated cutover with a short connection-loss window,
  and configure clients before the server restart takes effect:

1. Issue or obtain a server certificate for the Engine and, for mutual TLS,
   client certificates for the Gateway and CLI hosts.
2. Distribute the trust anchor (and client certificates) to **every**
   client environment first — Gateway and CLI hosts get the
   `APME_ENGINE_CLIENT_TLS_*` variables staged but the services are not
   restarted yet. Clients keep their old insecure channels until restart,
   so nothing breaks at this step. CLI hosts that miss this step fail with
   `UNAVAILABLE` after cutover and get no client-side hint: the one-shot
   hint is logged only on hosts that have the client TLS variables set.
3. In a maintenance window: set `APME_ENGINE_TLS_CERT_FILE`/`_KEY_FILE`
   (plus `APME_ENGINE_TLS_CLIENT_CA_FILE` for mutual TLS) on the Engine,
   restart the Engine, then restart the Gateway with the staged client
   variables applied.
4. Confirm with `apme health-check` (engine entry) and the Gateway's AI
   model listing and `/health` engine component, which use the same client
   policy.
5. Roll back by unsetting the variables on **both** sides and restarting
   the Engine and Gateway; the insecure bind remains the default.

## Alternatives Considered

### Always-on TLS with an internal CA

Removes the misconfiguration class entirely, but the reference single-pod
deployment gains nothing while every local developer and test run needs
certificate machinery. Rejected for now; the startup warning keeps the
exposure visible.

### Service mesh (mTLS sidecars)

Provides transport security without application changes but introduces
infrastructure ADR-004 does not include and contradicts the
single-process-group deployment unit. Rejected.

### Application-level token wrapping only

Encrypting just the credential fields leaves scan content and remediation
plans modifiable in transit and does not authenticate the Engine to
callers. Rejected as incomplete.

## Consequences

- Positive: credential-bearing Engine hops can be secured (and callers
  authenticated via mTLS) on split-topology deployments without touching
  the single-pod default; the same policy object covers every client.
- Positive: TLS misconfiguration surfaces loudly — CLI exits with a clean
  `Engine TLS configuration error` message, daemon startup reports the
  error instead of conflating it with a dead daemon, and the Gateway's
  `/health` engine component reports unavailable.
- Negative: no zero-downtime cutover (see Migration path); un-configured
  clients fail with `UNAVAILABLE` after the server enables TLS.
- Negative: on a non-loopback deployment that leaves TLS unset, the
  credential-bearing hop stays in cleartext; the startup warning is the
  only signal. This is an accepted deviation from the issue's blanket
  requirement, justified by the loopback reference deployment (ADR-004);
  operators of split deployments must opt in.
- Negative: one more environment-variable surface to document and rotate
  (cert/key/CA files on both server and client sides).

## Implementation Notes

- `src/apme_engine/daemon/grpc_tls.py` is the single policy module:
  `engine_server_credentials()`, `engine_client_credentials()`, the async
  `aio_engine_channel()` (credential resolution runs in a worker thread,
  ADR-007), and `sync_engine_channel()`. Unix-socket targets (`unix:`
  scheme) never negotiate TLS, and the server refuses a Unix-socket bind
  when server TLS is configured.
- Whitespace-only TLS variable values raise `EngineTlsConfigError` (a
  likely typo must not silently fall back to an insecure channel);
  empty/unset means "not configured" for deployment-template friendliness.
- `EngineTlsConfigError` propagates through health probes
  (`launcher._health_check`, `health_check.check_grpc_health`) instead of
  being reported as an unhealthy service.

## Related Decisions

- [ADR-001](ADR-001-grpc-communication.md): gRPC between services; this ADR
  adds transport security to those hops
- [ADR-004](ADR-004-podman-pod-deployment.md): single-pod default where
  the hop never leaves loopback (why TLS stays opt-in)
- [ADR-045](ADR-045-galaxy-auth-delegation.md): delegated this control as
  a follow-up; Galaxy tokens also flow on this hop
- [ADR-020](ADR-020-reporting-sink-grpc.md): Reporting sink transport,
  tracked separately (issue #532)

## References

- [Issue #509](https://github.com/ansible/apme/issues/509): TLS/mTLS for
  the Engine gRPC hop
- [Issue #628](https://github.com/ansible/apme/issues/628): at-rest token
  encryption (the other half of credential protection)
- [Issue #532](https://github.com/ansible/apme/issues/532): Gateway
  security umbrella, including the insecure Reporting sink gRPC transport
- [Issue #843](https://github.com/ansible/apme/issues/843): Prevent DNS
  rebinding in outbound Galaxy connections (Galaxy Proxy hop)

## Revision History

| Date | Author | Change |
|------|--------|-------|
| 2026-12-22 | AI-assisted | Initial proposal |
| 2026-12-22 | AI-assisted | Cold-review fixes: coordinated-cutover migration order, accurate default-roots claim, rename `APME_ENGINE_TLS_CA_FILE` → `APME_ENGINE_TLS_CLIENT_CA_FILE` (it verifies *client* certificates), whitespace-value guard, template sections (Consequences/Implementation Notes/Related Decisions/References) |
| 2026-12-22 | AI-assisted | Status changed to Implemented: `grpc_tls` policy module, Engine server and Gateway/CLI client wiring, daemon and health-probe error propagation, and the `DEPLOYMENT.md` variable reference delivered |
