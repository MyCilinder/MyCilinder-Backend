"""SQL access (psycopg 3). Every function takes the connection of the caller's transaction,
so the idempotency record, the quota increment and the video row commit together.

Names are fully qualified; values are always bound parameters (SEC-07).
"""
