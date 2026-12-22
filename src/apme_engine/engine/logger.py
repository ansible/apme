"""Backward-compatible alias for :mod:`apme_engine.logger`."""

from __future__ import annotations

import sys

from apme_engine import logger as _impl
from apme_engine.logger import (
    _handler as _handler,
)
from apme_engine.logger import (
    _logger as _logger,
)
from apme_engine.logger import (
    _silent as _silent,
)
from apme_engine.logger import (
    _SilentFilter as _SilentFilter,
)
from apme_engine.logger import (
    debug as debug,
)
from apme_engine.logger import (
    error as error,
)
from apme_engine.logger import (
    exception as exception,
)
from apme_engine.logger import (
    info as info,
)
from apme_engine.logger import (
    is_configured as is_configured,
)
from apme_engine.logger import (
    log_level_map as log_level_map,
)
from apme_engine.logger import (
    set_log_level as set_log_level,
)
from apme_engine.logger import (
    set_logger_channel as set_logger_channel,
)
from apme_engine.logger import (
    set_silent as set_silent,
)
from apme_engine.logger import (
    warning as warning,
)

sys.modules[__name__] = _impl
