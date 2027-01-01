"""Pytest configuration ensuring Windows uses SelectorEventLoop for psycopg 3 async."""

from __future__ import annotations

import asyncio
import selectors
import sys

import pytest


@pytest.fixture(scope="session")
def event_loop_policy() -> asyncio.AbstractEventLoopPolicy:
    if sys.platform == "win32":

        class _SelectorPolicy(asyncio.DefaultEventLoopPolicy):
            def new_event_loop(self) -> asyncio.AbstractEventLoop:
                return asyncio.SelectorEventLoop(selectors.SelectSelector())

        return _SelectorPolicy()
    return asyncio.get_event_loop_policy()
