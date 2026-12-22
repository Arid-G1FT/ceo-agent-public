FROM ghcr.io/astral-sh/uv@sha256:fc93e9ecd7218e9ec8fba117af89348eef8fd2463c50c13347478769aaedd0ce AS uv
FROM python@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3 AS build
COPY --from=uv /uv /usr/local/bin/uv
ADD backend.tar /opt/
WORKDIR /opt/backend
RUN uv sync --frozen --no-dev --no-editable --no-install-project

FROM python@sha256:54c85f3c47607a77f32adec749d3c81d1348bf25833671f512b26a9b6d778cb3
COPY --from=build /opt/backend /opt/backend
COPY payload/ /opt/ceo/
COPY context-manifest.json /opt/ceo/context-manifest.json
COPY payload/deploy/deerflow-l2/checkpoint-schema-ec3f3d4.json /opt/ceo/checkpoint-schema.json
RUN PYTHONPATH=/opt/ceo:/opt/backend /opt/backend/.venv/bin/python -B -c "import json; from scripts.deerflow_container_entry import MODES, config_path, gateway_config; [config_path(mode).write_text(json.dumps(gateway_config(mode=mode)), encoding='utf8') for mode in MODES]"
WORKDIR /work
USER 65532:65532
ENTRYPOINT ["/opt/backend/.venv/bin/python"]
CMD ["-c", "import deerflow; print('fixed DeerFlow runtime available')"]
