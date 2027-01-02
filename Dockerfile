FROM python:3.13-slim-trixie
LABEL org.opencontainers.image.source=https://github.com/greyok00/greysearch
RUN apt-get update && apt-get install -y --no-install-recommends chromium fonts-liberation && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
RUN useradd --create-home app && mkdir /data && chown app /data
USER app
ENV GREYSEARCH_HOME=/data GREYSEARCH_LIBRARY=/data/library GREYSEARCH_WIKI_DIR=/data/guides
RUN python -c "import ranking, sys; sys.exit(not ranking.fetch_model())"
VOLUME /data
ENTRYPOINT ["python", "greysearch_cli.py"]
CMD ["mcp"]
