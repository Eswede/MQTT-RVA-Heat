# Security

## Security notes

- The web UI has **no authentication**: keep it LAN-only, never port-forward.
  Use a VPN (e.g. Tailscale/WireGuard) for remote access.
- **CSRF guard (v0.24)**: POSTs and `GET /geo/set` whose `Origin`/`Referer`
  does not match the `Host` header are rejected with 403, so a web page from
  the internet cannot change your heating through a browser on the LAN.
  Behind a reverse proxy, forward the original `Host` header
  (nginx: `proxy_set_header Host $host;`, Caddy does this by default).
- The MQTT password is no longer echoed into the `/setup` page; leave the
  field empty to keep the stored password.
- `shadow` is the default mode. Nothing controls your heating until the
  downstream hardware (and you) say so.


---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
