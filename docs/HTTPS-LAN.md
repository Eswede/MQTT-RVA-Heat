# HTTPS LAN

## HTTPS on the LAN (Android app install)

Chrome on Android requires a secure context before it offers the
"Installera app" banner. On plain `http://<pi>:8080` the manifest still makes
"Lägg till på startskärmen" available, but it opens as a shortcut. To get the
full prompt, serve the UI over HTTPS with a certificate your phone trusts:

1. Create a small CA and a certificate for the Pi's hostname (e.g. with
   `step-ca`, or `openssl` + your own CA)
2. Put a reverse proxy (caddy/nginx) in front that terminates TLS for
   `https://mqtt-rva-heat.home.arpa` and proxies to `127.0.0.1:8080`, or pass
   `--ssl-certfile/--ssl-keyfile` to uvicorn
3. Install the CA certificate on the phone once
   (Settings → Security → Install certificate)
4. Open `https://…`, the padlock appears, and Chrome's menu offers
   *Installera app*

Everything stays on the LAN: the web UI has **no authentication**, so never
port-forward it and never expose the proxy publicly.


---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
