"""Personal radio layer: local listening database, collectors and (later) daily editions.

Kept as a sub-package so the upstream modules stay untouched. Nothing in here is
imported by the upstream server; the safe entry point (``safe_server``) is the only
consumer.
"""
