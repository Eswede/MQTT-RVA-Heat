FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# alla toppnivå-*.py måste med (regressionstest i tests/ hindrar att någon glöms)
COPY app.py regulator.py .
COPY static ./static
RUN useradd --system --no-create-home app \
    && mkdir /data && chown app:app /data
USER app
ENV MQTT_RVA_HEAT_DATA=/data TZ=Europe/Stockholm
EXPOSE 8080
HEALTHCHECK --interval=5m --timeout=10s --start-period=2m --retries=3 \
  CMD python -c "import os,time,sys; p=os.environ['MQTT_RVA_HEAT_DATA']+'/heartbeat'; sys.exit(0 if os.path.exists(p) and time.time()-os.path.getmtime(p)<600 else 1)"
CMD ["python", "-u", "app.py"]
