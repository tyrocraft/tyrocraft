# The Workflow Studio, or a worker for it: docs/guide/deployment.md
FROM python:3.11-slim@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d AS build
WORKDIR /src
RUN pip install --no-cache-dir uv==0.9.7
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY tyrocraft tyrocraft
RUN uv export --quiet --locked --no-dev --extra studio --extra postgres --no-emit-project > /requirements.txt \
    && uv build --quiet --wheel --out-dir /wheels

FROM python:3.11-slim@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d
COPY --from=build /requirements.txt /wheels /tmp/build/
RUN pip install --no-cache-dir --require-hashes -r /tmp/build/requirements.txt \
    && pip install --no-cache-dir --no-deps /tmp/build/*.whl \
    && rm -r /tmp/build \
    && useradd --uid 10001 --create-home studio \
    && install -d -o studio -g studio /data
USER studio
WORKDIR /data
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD \
    ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8765/health', timeout=4)"]
ENTRYPOINT ["tyrocraft"]
# The key of the encrypted store: not in the volume, which it protects
ENV TYROCRAFT_STORE_KEY=file:/run/secrets/tyrocraft_store_key
CMD ["studio", "--host", "0.0.0.0", "--settings", "/data/studio.json"]
