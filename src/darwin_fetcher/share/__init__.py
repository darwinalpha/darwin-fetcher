#src/darwin_fetcher/share/__init__.py
"""Tier 3 of the pipeline: runnable Python entry points.

Layout:

1. ``scripts/*_batch.sh``     - orchestration / reconciliation sweep
2. ``scripts/*_wrapper.sh``   - per-unit wrapper (checkpoint, events, freshness)
3. ``darwin_fetcher.share.*`` - fetch / clean / select ONE unit (this package)

Both modules are directly runnable (``python -m darwin_fetcher.share.fetch``)
and back the installed ``darwin-fetch`` / ``darwin-clean`` / ``darwin-select``
console scripts.
"""
