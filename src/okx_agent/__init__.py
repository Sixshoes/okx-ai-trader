"""OKX Dual-Engine AI Trading Agent."""

__version__ = "0.1.0"

try:
    import truststore

    truststore.inject_into_ssl()
except Exception:
    pass
