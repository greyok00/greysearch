FROM python:3.13-slim-bookworm
LABEL org.opencontainers.image.source=https://github.com/greyok00/greysearch
RUN apt-get update && apt-get install -y --no-install-recommends chromium poppler-utils && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
RUN useradd -m grey && mkdir /data && chown grey /data
USER grey
ENV GREYSEARCH_HOME=/data
RUN python -c "import ranking, sys; sys.exit(not ranking.fetch_model())"
VOLUME /data
ENTRYPOINT ["python", "greysearch_cli.py"]
CMD ["mcp"]
