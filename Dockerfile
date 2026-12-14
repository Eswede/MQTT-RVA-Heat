FROM python:3.13-slim
# v1.7.4: versionen in i imagen vid bygget (CI skickar taggnamnet), sa att
# startloggen sager vilken version som faktiskt kor. Utan den ar `:latest` en
# black box: taggen flyttar sig och ingenstans star det vad man fick.
ARG MRH_VERSION=dev
ENV MRH_VERSION=${MRH_VERSION}
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# alla toppnivå-*.py måste med (regressionstest i tests/ hindrar att någon glöms)
COPY app.py regulator.py state.py config.py store.py mqtt_bus.py weather.py control.py web.py .
COPY static ./static
RUN useradd --system --no-create-home app \
    && mkdir /data && chown app:app /data
USER app
ENV MQTT_RVA_HEAT_DATA=/data TZ=Europe/Stockholm
EXPOSE 8080
CMD ["python", "-u", "app.py"]
