"""Data-access abstraction for the analysis engine.

The analytical engine consumes DatasetView objects, not CSV paths. Today the
only implementation reads uploaded CSVs; future Vouch database sources can be
added without changing the analysis or conversation services.
"""
