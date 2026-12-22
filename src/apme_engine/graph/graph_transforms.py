"""Transform journal, replay, and application mixin for ContentGraph."""

from __future__ import annotations

from apme_engine.graph.graph_transform_apply import TransformApplyMixin
from apme_engine.graph.graph_transform_journal import TransformJournalMixin


class GraphTransformMixin(TransformJournalMixin, TransformApplyMixin):
    """Combined transform journal and application mixin."""
