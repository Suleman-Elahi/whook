# Use an official Python runtime as a parent image
FROM python:3.11-slim

# Set the working directory in the container
WORKDIR /app

# Create a non-root user first so later files can be owned by it
RUN groupadd -r whook && useradd -r -g whook whook

# Install uv
RUN pip install --no-cache-dir uv

# Copy the requirements file into the container at /app
COPY requirements.txt .
COPY pyproject.toml .

# Install any needed packages specified in requirements.txt
RUN uv pip install --system --no-cache-dir -r requirements.txt

# Copy the rest of the application's code into the container at /app
COPY . .

# Make the run script executable (local dev only: runs server+worker together)
RUN chmod +x ./run.sh && chown -R whook:whook /app

USER whook

# Expose port 5000 to the outside world
EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/healthz', timeout=5)"

# Command to run the application (compose overrides this for the worker)
CMD ["./run.sh"]
