FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/engine
COPY requirements-app.lock ./
RUN python -m pip install --no-cache-dir -r requirements-app.lock && python -m pip check
COPY dbe/ dbe/
COPY web/ web/
COPY probes/__init__.py probes/check_e01.py probes/
COPY examples/sut/ examples/sut/
COPY totem_bench/ totem_bench/
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --start-period=10s --interval=5s --timeout=8s --retries=8 CMD ["python","-c","import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/readyz',timeout=3).read()"]
CMD ["python","-m","uvicorn","dbe.api:app","--host","0.0.0.0","--port","8000","--no-access-log"]
