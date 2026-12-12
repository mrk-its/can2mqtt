ARG BUILD_FROM=ghcr.io/home-assistant/base:3.23
FROM $BUILD_FROM AS builder

RUN apk add --no-cache py3-pip git g++ make python3-dev
COPY ./ /app/

RUN pip install --break-system-packages --user /app

FROM $BUILD_FROM
RUN apk add python3
COPY --from=builder /root/.local /root/.local
COPY ./run.sh /app/run.sh

# Copy data for add-on
RUN chmod a+x /app/run.sh
RUN find /root/.local/
ENV PATH="/root/.local/bin:$PATH"
CMD [ "/app/run.sh" ]

LABEL \
    org.opencontainers.image.title="can2mqtt" \
    org.opencontainers.image.description="can2mqtt gateway" \
    org.opencontainers.image.source="https://github.com/mrk-its/can2mqtt" \
    org.opencontainers.image.licenses="MIT OR Apache-2.0"
