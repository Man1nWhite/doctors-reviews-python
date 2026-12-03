# SSRF: current boundary and requirements for a connection-level fix

**Status: not fixed.** Host allowlisting and the DNS checks in `app/security.py`
are preflight checks. Direct, internally created HTTP clients now validate and pin
a numeric address at connection time. This protection does not apply to Firefox,
an upstream proxy, or externally injected HTTP clients. Do not expose collection to untrusted clients without an
independent, enforced network egress boundary.

## Why a DNS cache or route check is insufficient

The browser can make main-frame requests, redirects, subresource requests and
JavaScript fetches. Playwright's route handler can validate a URL and resolve its
hostname, but the browser or proxy can subsequently resolve the hostname again.
A DNS response can change between those operations. Non-main-frame subresource preflight results are also cached for 30 seconds (up to 256 hosts), so a changed address may remain undetected for that interval. Main-frame navigation and additional-review fetches are not cached. An upstream HTTP CONNECT or
SOCKS proxy may resolve the target itself, so a local DNS check does not control
what address it connects to. Proxies, IPv6, DNS overrides and alternative network
paths all need to be covered; merely blocking private DNS results in Python is
not a connection-level guarantee.

## Deployment boundary

Run the browser and any proxy it uses in a network environment that enforces
outbound policy at the actual destination for **both IPv4 and IPv6**. Block
loopback, private, link-local, multicast, reserved, unspecified, internal service
and cloud metadata addresses, and block bypass paths such as direct UDP/QUIC.
If the browser must use a proxy, prevent direct outbound connections and enforce
the destination policy at that proxy as well. Avoid making sensitive services
reachable from the browser's network namespace; authenticate the API and rate
limit at an independent edge. These measures must be tested against the actual
runtime and network topology; a Compose bridge alone is not that boundary.

## Requirements for an application-managed solution

1. Every TCP connection, including browser requests, redirects, subresources,
   and additional-review fetches, must go through a controlled egress component.
   Deny all bypasses at the network layer, not just through browser options.
2. The component must resolve each hostname, reject mixed public/non-public
   answers, and connect directly to a validated numeric address without a second
   DNS lookup. Preserve the original hostname for HTTP Host and TLS SNI and
   certificate verification. Apply limits and timeouts to DNS and connections.
3. If an upstream proxy resolves hostnames, destination validation must occur
   on that proxy at connection time; otherwise do not route untrusted traffic
   through it. Authentication and connection failures must fail closed.
4. Tests must simulate public-to-private DNS rebinding and mixed IPv4/IPv6
   answers, and verify the connected socket address, not only a validator call.
   Exercise redirects, browser subresources, fetch, DNS failure, proxy paths,
   concurrent requests, reconnection and bypass attempts. Include integration
   tests against an isolated private listener, for both direct and proxy paths.
5. Keep provider access and anti-bot functionality under test with authorized
   live infrastructure before replacing the existing browser network stack.

Implementing the above for browser and proxy traffic requires a browser egress
component and a deployment boundary. The current repository has neither and
therefore cannot claim complete protection based on unit tests alone.

## Known-vulnerability test

`tests/test_ssrf_proxy_boundary.py` uses local listeners to demonstrate an
upstream proxy reaching a private destination after a successful preflight. It is
marked strict xfail until destination enforcement is implemented, so an unexpected
success fails CI and prompts removal of the xfail. It does not test Firefox or prove
that a deployment firewall works.

## Direct HTTP client scope

For internally created clients without a proxy, `PublicAddressBackend` resolves
at connection time, rejects mixed non-public answers and connects by numeric IP.
The request retains its original hostname for Host, SNI and certificate checks.
The implementation depends on the private backend injection point in the pinned
httpx/httpcore versions; it fails closed if the expected pool is absent. It is
covered by mocked transport tests and a local rebinding test, but not by live
provider integration tests. Explicitly supplied clients and proxy configurations
bypass this backend. Ambient `ALL_PROXY` is deliberately not used for this direct
path; set `HTTP_PROXY` or `HTTPS_PROXY` explicitly if a proxy is required, while
recognizing that such a proxy needs its own destination enforcement.
