# Development

## Development

The regulation brain is pure functions (`compute_inject`, `auto_regulate`,
`apply_regulation`) so it can be tested without a broker, web server or
network (heavy frameworks are stubbed automatically):

```bash
python3 tests/test_regulator.py            # eller: pytest tests -q
pytest tests/test_web_real.py -q           # egen korning, se nedan
```

**Tva korningar, inte en.** `tests/test_regulator.py` lagger stubbmoduler i
`sys.modules` vid import (`fastapi`, `paho`, `requests`, `uvicorn`) sa att
`app.py` ska ga att importera pa en bar Python. `tests/test_web_real.py` vill
tvaertom ha den *riktiga* FastAPI:n och en `TestClient`.

Kor man `pytest tests/` sorteras `test_regulator.py` forst, stubben vinner,
och `test_web_real.py` hoppas over — tyst, med exitkod 0. CI kor darfor filen
for sig sjalv i ett eget steg, och samma sak galler lokalt:

- snabbkoll pa logiken: `pytest tests/ -q`
- webb-routerna: `pytest tests/test_web_real.py -q`

`static/` holds the PWA assets (manifest, service worker, icons, hero image)
served by the `/static/{file}` route (extension allow-list, no path
traversal). `tests/vendor/` carries pure-Python jinja2/markupsafe so the
tests run on a bare Python with no extra packages.


---
[Tillbaka till README](https://github.com/Eswede/MQTT-RVA-Heat#readme)
