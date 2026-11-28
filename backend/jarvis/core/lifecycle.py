"""A process-wide "we are shutting down" signal.

uvicorn waits for open connections to finish before it exits, and the web UI always keeps a live-events stream open,
so without this a Ctrl+C would stall until the stream was force-cancelled. Long-lived streams watch this flag and end
by themselves the moment shutdown begins.
"""

import threading

shutting_down = threading.Event()
