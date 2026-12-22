# Running udl behind a reverse proxy

A hub is meant to be reached through a reverse proxy that terminates TLS. The proxy forwards
to udl on loopback (`127.0.0.1:8765` by default), and udl believes the proxy's
`X-Forwarded-For` and `X-Forwarded-Proto` headers only when the proxy's address is in
`[hub] trusted_proxies`.

```toml
[hub]
enabled = true
public_url = "https://udl.example.com"
trusted_proxies = ["127.0.0.1/32", "::1/128"]

[api]
host = "127.0.0.1"
port = 8765
api_key = "a long random secret"
```

- `trusted_proxies` is a list of CIDRs. It is empty by default, and **loopback is not trusted
  unless listed**: an unlisted proxy's `X-Forwarded-For` and `X-Forwarded-Proto` are ignored.
- The client address is the right-most `X-Forwarded-For` entry that is not itself a trusted
  proxy. Entries to its left are the client's own claim and are never believed. A malformed
  entry ends the walk at the last good address.
- `X-Forwarded-Host` is never believed. The Host check accepts loopback names and addresses and
  the host in `public_url` (on any bind address, including `0.0.0.0`); any other Host gets
  `421`.
- `[hub] public_url` and `[web] public_url`, when both are set, must be the same URL. The
  effective `public_url` is used for OAuth callbacks, cookie security and the Host check.
- `udl serve` refuses to start when `public_url`'s host is not loopback and `api.api_key` is
  unset. On a hub, every request without a key is the owner; behind a proxy, anyone who finds
  the public URL would otherwise be the owner.
- `/healthz` and `/readyz` answer any Host, without a key, with `{"status": "ok"}` and no other
  detail. Use them for the proxy's or Kubernetes' health checks.

## Caddy

Caddy terminates TLS and proxies to udl on loopback. Its requests come from `127.0.0.1` (or
`::1`), so list that in `trusted_proxies`.

```caddyfile
udl.example.com {
    reverse_proxy 127.0.0.1:8765
}
```

Caddy sets `X-Forwarded-For` and `X-Forwarded-Proto` itself; do not pass a client-supplied
`X-Forwarded-Host` through to udl (Caddy does not forward it by default).

## Pangolin (Traefik in front, Newt tunnel to udl)

Pangolin runs Traefik at the edge and a Newt tunnel client next to udl. Newt connects out to
Pangolin and forwards to udl on loopback, so on the udl side the peer is Newt's loopback
address (`127.0.0.1` or `::1`): add it to `trusted_proxies`.

In Pangolin, point the resource's target at `http://127.0.0.1:8765` and enable the proxy's
forwarded headers. Set `[hub] public_url` to the Pangolin resource URL
(`https://udl.example.com`). Traefik adds `X-Forwarded-For` and `X-Forwarded-Proto`; udl
ignores them unless Newt's peer address is in `trusted_proxies`.

## Cloudflare Tunnel

`cloudflared` runs on the same machine and forwards to udl on loopback. Its peer is
`127.0.0.1` (or `::1`), so add that to `trusted_proxies`; set `public_url` to the tunnel's
hostname.

```yaml
# ~/.cloudflared/config.yml
tunnel: udl
credentials-file: /etc/cloudflared/<tunnel-id>.json
ingress:
  - hostname: udl.example.com
    service: http://127.0.0.1:8765
  - service: http_status:404
```

Cloudflare sets `X-Forwarded-For` and `X-Forwarded-Proto`; `X-Forwarded-Host` is ignored by
udl, and the Host check still requires the Host header to be `public_url`'s host or loopback.

## Kubernetes ingress

Run udl as a Deployment behind an Ingress or Gateway. Point the Ingress at the Service on port
8765, set `[hub] public_url` to the external URL, and set `api.api_key` (the Ingress forwards
from pod/network addresses, not loopback, so the refusal applies). Put the Ingress controller's
pod CIDR in `trusted_proxies` so udl believes its forwarded headers.

```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: udl
  annotations:
    nginx.ingress.kubernetes.io/ssl-redirect: "true"
spec:
  tls:
    - hosts: [udl.example.com]
      secretName: udl-tls
  rules:
    - host: udl.example.com
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: udl
                port:
                  number: 8765
```

Probe `/healthz` (liveness) and `/readyz` (readiness); both answer any Host without a key.
Set `trusted_proxies` to the ingress controller's address or pod CIDR (for example
`10.0.0.0/8` for many cluster pod networks — use your cluster's actual range).

## Health checks and forwarded headers

```sh
curl -H 'Host: 192.0.2.10' http://127.0.0.1:8765/healthz
```

The body is always `{"status": "ok"}`. A request to any other path with a Host that is neither
loopback nor `public_url`'s host is refused with `421`, even from a trusted proxy, and
`X-Forwarded-Host` cannot change that.
