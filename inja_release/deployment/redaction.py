"""Remove secrets from text before it is written to a log or a status file."""

from __future__ import annotations

import os
import re
from typing import Iterable, Mapping, Optional

_SENSITIVE_NAME = re.compile(r"SECRET|PASSWORD|PASSWD|TOKEN|KEY", re.IGNORECASE)
_URL_CREDENTIALS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@")
# Values such as "true" in API_KEY_ENABLED=true are settings, not secrets.
_HARMLESS_VALUES = {"true", "false", "yes", "no", "on", "off", "none", "null"}
_MIN_EXPLICIT_LENGTH = 3
_MIN_ENVIRONMENT_LENGTH = 6
MASK = "***"


class Redactor:
    """Replace known secret values and URL credentials with ``***``.

    Secrets come from two places: values passed explicitly (the webhook
    secret, the database password) and the values of environment variables
    whose names contain SECRET, PASSWORD, PASSWD, TOKEN or KEY.
    """

    def __init__(
        self,
        secrets: Iterable[Optional[str]] = (),
        environ: Optional[Mapping[str, str]] = None,
    ):
        values = set()
        for secret in secrets:
            if secret and len(str(secret)) >= _MIN_EXPLICIT_LENGTH:
                values.add(str(secret))
        environment = os.environ if environ is None else environ
        for name, value in environment.items():
            value = (value or "").strip()
            if (
                _SENSITIVE_NAME.search(name)
                and len(value) >= _MIN_ENVIRONMENT_LENGTH
                and value.lower() not in _HARMLESS_VALUES
            ):
                values.add(value)
        # Longest first, so a secret that contains another is fully masked.
        self._values = sorted(values, key=len, reverse=True)

    def __call__(self, text: object) -> str:
        text = str(text)
        for value in self._values:
            text = text.replace(value, MASK)
        return _URL_CREDENTIALS.sub(r"\1" + MASK + "@", text)
