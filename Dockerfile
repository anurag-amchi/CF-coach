# The image for the API and the worker (slice 8c, decision #70). One image, two commands:
#   API:     uvicorn cf_coach.api.app:app
#   worker:  python -m cf_coach.worker
#
# An image is a frozen Linux filesystem with Python, our packages and our code in it.
# A container is one running copy of it. Each line below adds a "layer" on top of the
# last; Docker reuses a layer from the last build while nothing it depends on changed.
#
# Build and run it through docker-compose.yml:  docker compose --profile app up -d --build

# Start from Debian Linux with Python 3.14.5 already installed ("slim" = few extras)
FROM python:3.14.5-slim

# Copy the uv binary out of uv's own image (the same version as on the laptop)
COPY --from=ghcr.io/astral-sh/uv:0.13.0 /uv /bin/uv

# Every later command runs in /app inside the image
WORKDIR /app

# Install the dependencies BEFORE copying the code: this layer only depends on these two
# files, so a code change reuses it (seconds) instead of reinstalling everything.
#   --frozen   use uv.lock exactly; fail if it doesn't match pyproject.toml
#   --no-dev   no pytest in the image
#   --no-install-project   only the dependencies; our own package comes after the code
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# Now the code (and what alembic needs to migrate the database)
COPY src ./src
COPY alembic.ini ./
COPY migrations ./migrations
RUN uv sync --frozen --no-dev

# Use the virtualenv uv made, without "uv run" in front of every command
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

# The default command (the worker's service in docker-compose.yml replaces it).
# 0.0.0.0 = accept connections from outside the container, not only from inside it.
CMD ["uvicorn", "cf_coach.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
