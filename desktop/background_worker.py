"""Run one saved Windows profile without Electron or a polling renderer."""
from contextlib import contextmanager
import asyncio
import ctypes
import errno
import json
import os
from pathlib import Path
import subprocess
import time


@contextmanager
def profile_lock(root, should_wait):
    # A Windows byte-range lock is released even after a forced process exit.
    if os.name != "nt":
        yield True
        return
    import msvcrt
    with (root / "process.lock").open("a+b") as lock:
        while True:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                acquired = True
                break
            except OSError as error:
                if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                if not should_wait():
                    acquired = False
                    break
                time.sleep(.2)
        yield acquired


class BackgroundWorker:
    def __init__(self, plan_path, generation, app_file, profile):
        self.plan_path = Path(plan_path)
        self.generation = generation
        self.app_file = app_file
        self.profile = profile

    def enabled(self):
        try:
            plan = json.loads(self.plan_path.read_text(encoding="utf-8"))
            return (not plan.get("suspended") and plan.get("generation") == self.generation
                    and self.profile in plan["profiles"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False

    async def renew(self):
        from nyxor.browser_auth import import_context

        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                self.app_file, "--background-renew", str(self.plan_path.parent),
                self.generation, self.profile, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            output, _ = await asyncio.wait_for(process.communicate(), 38)
            if process.returncode or not self.enabled():
                return False
            await asyncio.wait_for(import_context(json.loads(output), renewal=True), 30)
            return True
        except (OSError, ValueError, RuntimeError, asyncio.TimeoutError):
            return False
        finally:
            if process and process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()

    async def run(self, runtime):
        from nyxor.browser_auth import context_path
        from nyxor.storage import load_settings
        def expiry():
            try:
                return float(json.loads(context_path().read_text(encoding="utf-8"))["expires_at"])
            except (OSError, ValueError, KeyError, TypeError):
                return None

        expires = expiry()
        energy_saver = load_settings().get("energy_saver", False)
        renewal = None
        retry_at = 0
        power = None
        try:
            runtime.start_farming()
            while self.enabled():
                prevent_sleep = runtime.is_farming() and not energy_saver
                if prevent_sleep != power:
                    ctypes.windll.kernel32.SetThreadExecutionState(
                        0x80000000 | (0x1 if prevent_sleep else 0)
                    )
                    power = prevent_sleep
                if renewal and renewal.done():
                    if renewal.result():
                        expires = expiry()
                        if not runtime.is_farming():
                            runtime.start_farming()
                    renewal = None
                    retry_at = time.monotonic() + 120
                if expires is None and not runtime.is_farming():
                    break
                if expires is not None and expires <= time.time() + 120 and not renewal and time.monotonic() >= retry_at:
                    renewal = asyncio.create_task(self.renew())
                await asyncio.sleep(2)
        except ValueError:
            return 2
        finally:
            if renewal:
                renewal.cancel()
                await asyncio.gather(renewal, return_exceptions=True)
            await runtime.stop()
            if power:
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        return 0
