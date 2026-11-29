import json


class EventBus:
    def __init__(self, ws_manager):
        self.ws_manager = ws_manager
        self._loop = None
        # Ghost Handler Desktop (M2): in-process observers for the native
        # shell. Additive only — the websocket broadcast path is unchanged.
        self.subscribers = []

    def set_loop(self, loop):
        self._loop = loop  #store the main event loop

    async def publish(self, event: dict):
        for cb in tuple(self.subscribers):
            try:
                cb(event)
            except Exception as e:  # noqa: BLE001 — isolate subscriber failures
                print("EventBus subscriber error:", e)
        try:
            await self.ws_manager.broadcast(json.dumps(event))
        except Exception as e:  # noqa: BLE001 — websocket broadcast must not crash bus
            print("EventBus error:", e)

    def _schedule_publish(self, loop, event: dict) -> None:
        if loop.is_running() and not loop.is_closed():
            loop.create_task(self.publish(event))

    def publish_sync(self, event: dict):
        # schedule on main loop without blocking dispatcher thread
        loop = self._loop
        if loop and loop.is_running() and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._schedule_publish, loop, event)
            except RuntimeError:
                pass
        