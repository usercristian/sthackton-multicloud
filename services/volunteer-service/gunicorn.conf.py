"""Gunicorn configuration of volunteer-service.

Bind address, workers and threads stay on the Dockerfile command line; this
file only controls the worker lifecycle.
"""

# Must stay False. With preload, app.py would run in the master before
# fork(): the boto3 session and its connection pool would be shared between
# workers, and the OpenTelemetry background threads (batch processors and
# metric reader) would not exist in the forked workers, silently stopping
# the export.
preload_app = False


def worker_exit(server, worker):
    """Flushes pending telemetry before the worker process ends."""
    import telemetry

    telemetry.shutdown()
