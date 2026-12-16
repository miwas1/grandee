"""Serialise every call into pdfium.

pdfium (used through pypdfium2 for rendering) is not thread-safe. Django's
development server and the OCR thread pool run on several threads, and two
concurrent renders crash the whole process. All pdfium work in Grandee goes
through :data:`PDFIUM_LOCK`.
"""
from __future__ import annotations

import threading

PDFIUM_LOCK = threading.RLock()
