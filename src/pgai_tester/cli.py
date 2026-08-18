"""Command line entry point.

    pgai doctor              preflight the setup before spending money on a call
    pgai call 01             run one scenario end to end
    pgai batch               run the whole suite, one call at a time
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import sys

import httpx
import uvicorn
from rich.console import Console

from .config import ALLOWED, CALLS_DIR, caller_id, env, public_host
from .scenario import Scenario
from .server import CallSession, app

console = Console()
TEST_LINE = "+18054398008"


def next_call_id() -> str:
    used = [int(m.group(1)) for p in CALLS_DIR.glob("call-*")
            if (m := re.fullmatch(r"call-(\d+)", p.name))]
    return f"call-{max(used, default=0) + 1:02d}"


@contextlib.asynccontextmanager
async def serving(port: int):
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started and not task.done():
        await asyncio.sleep(0.05)
    try:
        yield
    finally:
        server.should_exit = True
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(task, timeout=5)


async def run_call(ref: str, prompt_version: str) -> dict:
    from .telephony import hangup, place_call

    scenario = Scenario.load(ref)
    call_id = next_call_id()
    session = CallSession(call_id, scenario, prompt_version).register()
    port = int(env("PORT", "8080"))
    max_seconds = int(env("MAX_CALL_SECONDS", "210"))

    console.print(f"[bold]{call_id}[/bold]  {scenario.id} - {scenario.title}")
    console.print(f"  persona: {scenario.persona.name} ({scenario.persona.voice})  "
                  f"prompt: {prompt_version}")

    async with serving(port):
        ws_url = f"wss://{public_host()}/ws"
        sid = await asyncio.to_thread(place_call, TEST_LINE, ws_url, call_id, max_seconds)
        session.call_sid = sid
        console.print(f"  dialing {TEST_LINE} ... [dim]{sid}[/dim]")
        try:
            await asyncio.wait_for(session.done.wait(), timeout=max_seconds + 60)
        except asyncio.TimeoutError:
            console.print("  [yellow]timed out waiting for the call to finish[/yellow]")
        await asyncio.to_thread(hangup, sid)
        await asyncio.sleep(0.5)

    meta = session.finalize()
    status = meta.get("outcome", {}).get("outcome", "?")
    console.print(f"  [green]done[/green] {meta.get('duration_seconds')}s  "
                  f"{meta.get('turns')} turns  outcome={status}")
    for obs in meta.get("observations", []):
        console.print(f"    [yellow]flag[/yellow] ({obs.get('severity')}) {obs.get('note')}")
    return meta


async def run_batch(prompt_version: str, only: list[str] | None) -> None:
    scenarios = Scenario.all()
    if only:
        scenarios = [s for s in scenarios if any(s.id.startswith(o) for o in only)]
    console.print(f"[bold]{len(scenarios)} scenarios[/bold] - sequential, one call at a time\n")
    for scenario in scenarios:
        try:
            await run_call(scenario.id, prompt_version)
        except Exception as exc:  # one bad call should not kill the run
            console.print(f"  [red]failed[/red] {scenario.id}: {exc}")
        console.print()
        await asyncio.sleep(3)


async def doctor() -> int:
    ok = True

    def check(label: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and passed
        mark = "[green]ok[/green]  " if passed else "[red]FAIL[/red]"
        console.print(f"  {mark} {label} [dim]{detail}[/dim]")

    console.print("[bold]environment[/bold]")
    for name in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_CALLER_ID", "OPENAI_API_KEY"):
        check(name, bool(env(name, "")))

    import shutil
    check("ffmpeg on PATH", shutil.which("ffmpeg") is not None)
    check("test line allowlisted", TEST_LINE in ALLOWED, f"allowed: {', '.join(sorted(ALLOWED))}")

    console.print("\n[bold]twilio[/bold]")
    try:
        from .telephony import client
        account = await asyncio.to_thread(lambda: client().api.accounts(env("TWILIO_ACCOUNT_SID")).fetch())
        check("credentials", account.status == "active", account.status)
        numbers = await asyncio.to_thread(lambda: client().incoming_phone_numbers.list(limit=50))
        owned = {n.phone_number for n in numbers}
        check("caller id owned by account", caller_id() in owned,
              caller_id() if caller_id() in owned else f"have: {', '.join(sorted(owned)) or 'none'}")
    except Exception as exc:
        check("credentials", False, str(exc)[:90])

    console.print("\n[bold]ingress[/bold]")
    port = int(env("PORT", "8080"))
    async with serving(port):
        url = f"https://{public_host()}/health"
        try:
            async with httpx.AsyncClient(timeout=10) as http:
                resp = await http.get(url)
            check("tunnel reaches local server", resp.status_code == 200, url)
        except Exception as exc:
            check("tunnel reaches local server", False, f"{url} - {type(exc).__name__}")

    console.print("\n[bold]scenarios[/bold]")
    try:
        scenarios = Scenario.all()
        check("load cleanly", bool(scenarios), f"{len(scenarios)} found")
    except Exception as exc:
        check("load cleanly", False, str(exc)[:90])

    console.print("\n[green]ready to call[/green]" if ok else "\n[red]fix the above first[/red]")
    return 0 if ok else 1


def main() -> None:
    parser = argparse.ArgumentParser(prog="pgai", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="preflight the setup")

    call = sub.add_parser("call", help="run one scenario")
    call.add_argument("scenario")
    call.add_argument("--prompt", default="patient_v1")

    batch = sub.add_parser("batch", help="run the whole suite")
    batch.add_argument("--prompt", default="patient_v1")
    batch.add_argument("--only", nargs="*")

    sub.add_parser("scenarios", help="list scenarios")

    args = parser.parse_args()
    if args.cmd == "doctor":
        sys.exit(asyncio.run(doctor()))
    elif args.cmd == "call":
        meta = asyncio.run(run_call(args.scenario, args.prompt))
        print(json.dumps(meta.get("outcome", {}), indent=2))
    elif args.cmd == "batch":
        asyncio.run(run_batch(args.prompt, args.only))
    elif args.cmd == "scenarios":
        for s in Scenario.all():
            console.print(f"[bold]{s.id}[/bold]  {s.title}  [dim]({s.persona.name}, {s.persona.voice})[/dim]")


if __name__ == "__main__":
    main()
