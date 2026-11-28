"""Fire-and-forget tasks that stay referenced until they are done."""

import asyncio


def spawn(background: set, coro):
    """Starts `coro` as a task and keeps it in `background` until done (a task nobody references can be collected)."""
    task = asyncio.create_task(coro)
    background.add(task)
    task.add_done_callback(background.discard)
    return task
