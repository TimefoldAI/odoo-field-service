FROM python:3.12-slim

# Without output buffering, the container log shows each line at once.
ENV PYTHONUNBUFFERED=1
# In a container, the receiver listens on all interfaces of the container.
ENV TIMEFOLD_WEBHOOK_HOST=0.0.0.0

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 1000 fsm

USER fsm

# The credentials come from environment variables at run time.
ENTRYPOINT ["timefold-fsm"]
CMD ["doctor"]
