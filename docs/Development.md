# Development

## Development

The regulation brain is pure functions (`compute_inject`, `auto_regulate`,
`apply_regulation`) so it can be tested without a broker, web server or
network (heavy frameworks are stubbed automatically):

```bash
python3 tests/test_regulator.py    # or: pytest tests -q
```

`static/` holds the PWA assets (manifest, service worker, icons, hero image)
served by the `/static/{file}` route (extension allow-list, no path
traversal). `tests/vendor/` carries pure-Python jinja2/markupsafe so the
tests run on a bare Python with no extra packages.


---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
