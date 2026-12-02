"""Runs at start of every python process when tools/usage is on PYTHONPATH: turns on LLM usage counting."""
try:
    import usage_log
    usage_log.install()
except Exception:                                               # noqa: BLE001  never break the job over counting
    pass
