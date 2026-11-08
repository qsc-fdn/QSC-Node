# coding=utf-8
# Distributed under the MIT software license, see the accompanying
# file LICENSE or http://www.opensource.org/licenses/mit-license.php.
import os


def resolve_mining_thread_count(configured: int, cores: int = None) -> int:
    """Resolve 0/auto into a bounded thread count that leaves CPU headroom."""
    if configured and configured > 0:
        return int(configured)
    cores = int(cores or os.cpu_count() or 2)
    return max(1, min(4, cores // 2))
