"""A fix for max_ratelimit_timeout in discord.py 2.7.

It refuses a request if the rate limit resets later than the timeout, even with requests to
spare. New posts have a 5 minute window, so the second one was always refused.
"""

from discord.http import Ratelimit

_acquire = Ratelimit.acquire


async def acquire(self: Ratelimit) -> None:
    if self.is_expired():
        self.reset()
    if self.remaining <= 0:  # really used up
        await _acquire(self)
        return
    timeout, self._max_ratelimit_timeout = self._max_ratelimit_timeout, None
    try:
        await _acquire(self)  # doesn't wait, since there are requests left
    finally:
        self._max_ratelimit_timeout = timeout


def install() -> None:
    Ratelimit.acquire = acquire
