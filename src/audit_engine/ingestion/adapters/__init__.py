"""One adapter per source system, each returning an ``IngestResult``."""

from audit_engine.ingestion.adapters import (
    generic,
    gstr2b,
    tally_daybook,
    tally_masters,
    tally_xml,
    zoho,
)

__all__ = ["generic", "gstr2b", "tally_daybook", "tally_masters", "tally_xml", "zoho"]
