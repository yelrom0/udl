"""Markdown text in a schema (45.31): `format: markdown` tells a generated page to draw the text
with the Markdown component, without a list by hand."""

# System Imports
from typing import Annotated

# Package Imports
from pydantic import Field

Markdown = Annotated[str, Field(json_schema_extra={"format": "markdown"})]
"""Text a page draws as markdown."""
