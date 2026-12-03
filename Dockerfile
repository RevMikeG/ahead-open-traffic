FROM python:3.13-slim
WORKDIR /app
COPY collector.py server.py roadcache.py countries.json ./
COPY providers ./providers
RUN mkdir /data && chown 65532:65532 /data
USER 65532:65532
CMD ["python", "-u", "collector.py", "--output", "/data"]
