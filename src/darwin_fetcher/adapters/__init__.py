"""Vendor adapters owned by darwin-fetcher.

darwin-collector supplies the engine (executor, retry, rate limiting,
pagination, key rotation) plus the ``BaseAdapter`` contract and registers any
subclass through ``AdapterManager.register()``. It ships no per-vendor
knowledge: an adapter's endpoint routes, business-code table, response
envelope and vendor defaults live here, next to the config that drives them.

Anything that turns out to be generic (a new pagination strategy, a shared
retry rule, a key-pool improvement) goes upstream into darwin-collector
instead of being duplicated here.
"""

from .baostock import BaostockAdapter
from .finzdata import FinzdataAdapter
from .ftshare import FtshareAdapter
from .fuyao import FuyaoAdapter
from .massive import MassiveAdapter
from .ohlcvault import OhlcvaultAdapter
from .tickflow import TickflowAdapter
from .tufile import TufileAdapter
from .tushare import TushareAdapter
from .yfinance import YfinanceAdapter
from .zzshare import ZzshareAdapter

__all__ = [
    "BaostockAdapter",
    "FinzdataAdapter",
    "FtshareAdapter",
    "FuyaoAdapter",
    "MassiveAdapter",
    "OhlcvaultAdapter",
    "TickflowAdapter",
    "TufileAdapter",
    "TushareAdapter",
    "YfinanceAdapter",
    "ZzshareAdapter",
]
