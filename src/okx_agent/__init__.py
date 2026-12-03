"""PokéTrade OKX Zero-Key Dual-Person Spot Ledger & Principal-Recovery Assistant."""

__version__ = "0.2.0"

try:
    import truststore

    truststore.inject_into_ssl()
except Exception:
    pass
