FROM postgres:17-alpine
COPY probe.sh /usr/local/bin/ceo-validation
USER postgres
ENTRYPOINT ["/bin/sh", "/usr/local/bin/ceo-validation"]
