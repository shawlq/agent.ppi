"""Deprecated: logic moved to src/client.py.

Console loads the agent client dynamically via tests/console/server.py.
Kept as a pointer so old imports fail loudly with a clear message.
"""

raise ImportError(
    "tests.console.ros_client is deprecated; "
    "use src/client.py (loaded by server.load_agent)"
)
