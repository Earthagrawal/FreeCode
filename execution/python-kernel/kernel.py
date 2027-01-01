"""One local Jupyter kernel per notebook, controlled by the Node extension's pipes."""

import asyncio
from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
import threading


def send(**message):
    print(json.dumps(message, ensure_ascii=True), flush=True)


def forward(message):
    kind = message["msg_type"]
    if kind in {"stream", "display_data", "update_display_data", "execute_result",
                "execute_input", "error", "clear_output", "input_request"}:
        send(type=kind, content=message["content"])


async def serve(manager, client):
    loop = asyncio.get_running_loop()
    commands = asyncio.Queue()

    # Windows asyncio pipes and ZMQ don't share a portable stdin reader.
    # Only this thread reads the pipe. All Jupyter calls stay on the event loop.
    def read_commands():
        try:
            with open(sys.stdin.fileno(), "rb", closefd=False) as pipe:
                for line in pipe:
                    loop.call_soon_threadsafe(commands.put_nowait, line)
        finally:
            loop.call_soon_threadsafe(commands.put_nowait, None)

    threading.Thread(target=read_commands, daemon=True).start()
    ready = False

    async def execute(code):
        nonlocal ready
        if not ready:
            await client.wait_for_ready(timeout=45)
            ready = True
        reply = await client.execute_interactive(
            code, allow_stdin=True, stdin_hook=forward, output_hook=forward
        )
        result = reply["content"]
        send(type="done", success=result["status"] == "ok", count=result.get("execution_count", 0))

    read = asyncio.create_task(commands.get())
    active = None
    try:
        while True:
            done, _ = await asyncio.wait(
                [read, active] if active else [read], timeout=2 if active else None,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done and not await manager.is_alive():
                raise RuntimeError("Python kernel exited. Check that the selected Python has ipykernel.")
            if active in done:
                active.result()
                active = None
            if read not in done:
                continue
            line = read.result()
            if line is None:
                return
            request = json.loads(line)
            kind = request["type"]
            if kind == "shutdown":
                return
            if kind == "execute":
                if active:
                    raise RuntimeError("Another cell is already executing.")
                active = asyncio.create_task(execute(request["code"]))
            elif kind == "input" and active:
                client.input(request["value"])
            elif kind == "interrupt" and active:
                if ready:
                    await manager.interrupt_kernel()
                else:
                    active.cancel()
                    await asyncio.gather(active, return_exceptions=True)
                    active = None
                    send(type="done", success=False, count=0)
            read = asyncio.create_task(commands.get())
    finally:
        read.cancel()
        if active:
            active.cancel()
            await asyncio.gather(active, return_exceptions=True)


async def main():
    python = sys.executable
    for package in ("ipykernel", "jupyter_client"):
        if find_spec(package) is None:
            send(type="missing", message=f"{package} not found. Install ipykernel and its dependencies for {python} and run the cell again.")
            return
    from jupyter_client import AsyncKernelManager

    folder = Path(python).parent
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    paths = [str(folder)]
    if (folder.parent / "pyvenv.cfg").is_file():
        env["VIRTUAL_ENV"] = str(folder.parent)
    else:
        paths.append(str(folder / "Scripts"))
    env["PATH"] = os.pathsep.join([*paths, env.get("PATH", "")])
    manager = AsyncKernelManager(kernel_name="python3")
    manager.kernel_spec.argv = [python, "-m", "ipykernel_launcher", "-f", "{connection_file}"]
    client = None
    try:
        await manager.start_kernel(
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        client = manager.client()
        client.start_channels()
        await serve(manager, client)
    finally:
        if client:
            client.stop_channels()
        if manager.has_kernel:
            await manager.shutdown_kernel(now=True)


if __name__ == "__main__":
    try:
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        asyncio.run(main())
    except Exception as error:
        send(type="fatal", message=str(error) or type(error).__name__)
        sys.exit(1)
