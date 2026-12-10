"""Pydantic response models for the REST API."""

from __future__ import annotations

import ipaddress
import socket
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

__all__ = [
    "BaseModel",
    "Field",
    "Literal",
    "field_validator",
    "ipaddress",
    "socket",
    "urlsplit",
]
