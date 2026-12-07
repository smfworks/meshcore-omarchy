"""mcx: command-line client for mcxd."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from mcx import __version__
from mcx import config as cfg
from mcx.flash import cli as flash_cli
from mcx.paths import Paths, default_paths

APP_NAME = "MeshCore"


class DaemonError(RuntimeError):
    pass


class Client:
    def __init__(self, paths: Paths, timeout: float = 30.0) -> None:
        self.paths = paths
        config = cfg.load(paths.config_file)
        self.base = f"http://127.0.0.1:{config.web.port}"
        self.timeout = timeout

    def token(self) -> str:
        try:
            return self.paths.token_file.read_text().strip()
        except FileNotFoundError as exc:
            raise DaemonError(
                "mcxd has not run yet (no API token); start it with: systemctl --user start mcxd"
            ) from exc

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)  # noqa: S310 - fixed loopback URL
        req.add_header("Authorization", f"Bearer {self.token()}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - fixed loopback URL
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            try:
                message = json.loads(exc.read()).get("error", exc.reason)
            except (ValueError, AttributeError):
                message = exc.reason
            raise DaemonError(str(message)) from exc
        except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
            raise DaemonError("mcxd is not running (systemctl --user start mcxd)") from exc
        return json.loads(raw) if raw else None


def _print(data: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2, default=str))


def resolve_peer(client: Client, kind: str, peer: str) -> str:
    if kind == "channel":
        if peer.isdigit():
            return peer
        for ch in client.call("GET", "/api/channels"):
            if ch["name"].lower() == peer.lower().lstrip("#") or ch["name"].lower() == peer.lower():
                return str(ch["idx"])
        raise DaemonError(f"no channel named {peer!r}")
    contacts = client.call("GET", "/api/contacts")
    exact = [c for c in contacts if c["name"] == peer]
    if len(exact) == 1:
        return str(exact[0]["public_key"])
    by_key = [c for c in contacts if c["public_key"].startswith(peer.lower())]
    if len(by_key) == 1:
        return str(by_key[0]["public_key"])
    raise DaemonError(f"{peer!r} does not match exactly one contact")


def cmd_status(client: Client, args: argparse.Namespace) -> int:
    try:
        st = client.call("GET", "/api/status")
    except DaemonError as exc:
        if args.json:
            print(json.dumps({"running": False, "error": str(exc)}))
            return 0
        raise
    st["running"] = True
    if args.json:
        print(json.dumps(st, default=str))
        return 0
    me = st.get("self") or {}
    radio = me.get("radio") or {}
    link = "connected" if st["connected"] else "offline"
    print(f"mcxd      running, radio {link}")
    if st.get("last_error"):
        print(f"error     {st['last_error']}")
    if st.get("device"):
        print(f"device    {st['device']['model']} firmware {st['device']['firmware']}")
    if me:
        print(f"node      {me['name']} ({me['public_key_prefix']}…)")
        print(
            f"radio     {radio['freq_mhz']} MHz BW{radio['bw_khz']} SF{radio['sf']} "
            f"CR{radio['cr']} {radio['tx_power_dbm']} dBm"
        )
    if st.get("battery_mv"):
        print(f"battery   {st['battery_mv']} mV")
    if st.get("noise_floor") is not None:
        print(f"noise     {st['noise_floor']} dBm")
    air = st["airtime"]
    print(
        f"airtime   {air['used_s']:.1f}s in the last hour ({air['duty_pct']:.2f}%), "
        f"bot {air['bot_used_s']:.1f}/{air['bot_budget_s']:.0f}s"
    )
    print(f"contacts  {st['contacts']}")
    bot = st["bot"]
    state = "KILLED" if bot["killed"] else ("on" if bot["active"] else "off")
    print(
        f"ai bot    {state}; contacts {len(bot['allow_contacts'])}, "
        f"channels {', '.join(bot['allow_channels']) or 'none'}"
    )
    maps = st.get("maps", {})
    if maps.get("state") != "absent":
        print(
            f"maps      {maps['state']} {maps['chunks_done']}/{maps['chunks_total']} chunks, "
            f"{maps['bytes_done'] / 1e9:.1f} GB"
        )
    return 0


def cmd_widget(client: Client, args: argparse.Namespace) -> int:
    """One JSON line for the bar widget."""
    try:
        st = client.call("GET", "/api/status")
    except DaemonError:
        print(json.dumps({"running": False, "connected": False}))
        return 0
    print(
        json.dumps(
            {
                "running": True,
                "connected": st["connected"],
                "name": (st.get("self") or {}).get("name", ""),
                "contacts": st["contacts"],
                "recent": st["unread_hint"],
                "battery_mv": st.get("battery_mv"),
                "noise_floor": st.get("noise_floor"),
                "duty_pct": st["airtime"]["duty_pct"],
                "bot": "killed" if st["bot"]["killed"] else ("on" if st["bot"]["active"] else "off"),
            }
        )
    )
    return 0


def cmd_open(client: Client, args: argparse.Namespace) -> int:
    url = client.call("POST", "/api/login-code")["url"]
    for launcher in ("omarchy-launch-webapp", "xdg-open"):
        exe = shutil.which(launcher)
        if exe:
            subprocess.Popen(  # noqa: S603 - fixed launcher and loopback URL
                [exe, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
            )
            return 0
    print(f"Open {client.base} after signing in at /login (token in {client.paths.token_file})")
    return 1


def cmd_contacts(client: Client, args: argparse.Namespace) -> int:
    rows = client.call("GET", "/api/contacts")
    if args.json:
        _print(rows, True)
        return 0
    if not rows:
        print("no contacts yet (adverts you hear show up under: mcx heard)")
    for c in rows:
        hops = "flood" if c["out_path_len"] < 0 else f"{c['out_path_len']} hop(s)"
        print(f"{c['public_key'][:12]}  {c['type']:<9} {hops:<10} {c['name']}")
    return 0


def cmd_heard(client: Client, args: argparse.Namespace) -> int:
    rows = client.call("GET", "/api/heard")
    if args.json:
        _print(rows, True)
        return 0
    if not rows:
        print("no new nodes heard since mcxd started")
    for n in rows:
        print(f"{n['public_key'][:12]}  {n['name']}")
    return 0


def cmd_channels(client: Client, args: argparse.Namespace) -> int:
    rows = client.call("GET", "/api/channels")
    if args.json:
        _print(rows, True)
        return 0
    for ch in rows:
        print(f"{ch['idx']:>2}  {ch['name']}{'  (public)' if ch['is_public'] else ''}")
    return 0


def cmd_messages(client: Client, args: argparse.Namespace) -> int:
    peer = resolve_peer(client, args.kind, args.peer)
    rows = client.call("GET", f"/api/messages?kind={args.kind}&peer={peer}")
    if args.json:
        _print(rows, True)
        return 0
    for m in rows:
        arrow = ">" if m["direction"] == "out" else "<"
        status = f" [{m['status']}]" if m["direction"] == "out" else ""
        print(f"{arrow} {m['text']}{status}")
    return 0


def cmd_send(client: Client, args: argparse.Namespace) -> int:
    peer = resolve_peer(client, args.kind, args.peer)
    text = " ".join(args.text)
    est = client.call("POST", "/api/estimate", {"kind": args.kind, "peer": peer, "text": text})
    body = {"kind": args.kind, "peer": peer, "text": text, "confirm_public": args.confirm_public}
    msg = client.call("POST", "/api/send", body)
    print(
        f"queued ({est['bytes']}/{est['limit']} bytes, ~{est['airtime_s']:.2f}s on air), "
        f"status {msg.get('status')}"
    )
    return 0


def cmd_advert(client: Client, args: argparse.Namespace) -> int:
    if not args.yes:
        print("This transmits your node's name and position (if set). Re-run with --yes to send.")
        return 1
    client.call("POST", "/api/advert", {"flood": args.flood, "confirm": True})
    print("advert sent" + (" (flood)" if args.flood else " (zero-hop)"))
    return 0


def cmd_node(client: Client, args: argparse.Namespace) -> int:
    key = resolve_peer(client, "dm", args.peer)
    if args.action == "login":
        import getpass

        result = client.call("POST", f"/api/node/{key}/login", {"password": getpass.getpass("Password: ")})
    elif args.action == "logout":
        result = client.call("POST", f"/api/node/{key}/logout")
    else:
        result = client.call("POST", f"/api/node/{key}/request/{args.action}")
    print(json.dumps(result, indent=2, default=str))
    return 0


def cmd_trace(client: Client, args: argparse.Namespace) -> int:
    print(json.dumps(client.call("POST", "/api/trace", {"path": args.path}), indent=2, default=str))
    return 0


def cmd_bot(client: Client, args: argparse.Namespace) -> int:
    if args.action == "active":
        try:
            return 0 if client.call("GET", "/api/status")["bot"]["active"] else 1
        except DaemonError:
            return 1
    st = client.call("GET", "/api/status")["bot"]
    if args.action == "status":
        print(json.dumps(st, indent=2))
        return 0
    if args.action == "kill":
        client.call("POST", "/api/bot/kill")
        print("ai bot killed (mcx bot revive to clear)")
        return 0
    if args.action == "revive":
        client.call("POST", "/api/bot/revive")
        print("kill switch cleared")
        return 0
    if args.action in ("on", "off"):
        client.call("POST", "/api/bot", {"enabled": args.action == "on"})
        print(f"ai bot {args.action}")
        return 0
    if not args.value:
        raise DaemonError(f"mcx bot {args.action} needs a value")
    if args.action in ("allow-contact", "deny-contact"):
        values = list(st["allow_contacts"])
        key = resolve_peer(client, "dm", args.value) if args.action == "allow-contact" else args.value
        values = (
            [*values, key]
            if args.action == "allow-contact"
            else [v for v in values if not v.startswith(key) and not key.startswith(v)]
        )
        client.call("POST", "/api/bot", {"allow_contacts": sorted(set(values))})
    else:
        values = list(st["allow_channels"])
        values = (
            [*values, args.value]
            if args.action == "allow-channel"
            else [v for v in values if v.lower() != args.value.lower()]
        )
        client.call("POST", "/api/bot", {"allow_channels": sorted(set(values))})
    print(json.dumps(client.call("GET", "/api/status")["bot"], indent=2))
    return 0


def cmd_maps(client: Client | None, args: argparse.Namespace, paths: Paths) -> int:
    from mcx.maps import download as dl

    out_dir = paths.maps_dir / "us"
    if args.action == "status":
        print(json.dumps(dl.status(out_dir), indent=2))
        return 0
    if args.action == "assets":
        from mcx.maps.assets import install_assets

        install_assets(paths.maps_dir / "assets")
        return 0
    paths.ensure()
    dl.download(
        out_dir, maxzoom=args.maxzoom, floor=int(args.floor_gb * 1024**3), log=lambda m: print(m, flush=True)
    )
    return 0


def cmd_omarchy(args: argparse.Namespace) -> int:
    from mcx import omarchy

    mcx = shutil.which("mcx") or str(Path.home() / ".local/bin/mcx")
    menu = omarchy.config_home() / "omarchy" / "extensions" / "omarchy-menu.jsonc"
    apps = omarchy.data_home() / "applications"
    desktop = apps / "meshcore-omarchy.desktop"
    icon = omarchy.data_home() / "icons" / "meshcore-omarchy.svg"
    if args.action == "install":
        share = Path(args.share)
        menu.parent.mkdir(parents=True, exist_ok=True)
        current = menu.read_text() if menu.exists() else "{\n}\n"
        menu.write_text(omarchy.install_menu(current, mcx))
        icon.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(share / "icon.svg", icon)
        apps.mkdir(parents=True, exist_ok=True)
        desktop.write_text(omarchy.desktop_entry(mcx, icon))
        target = omarchy.install_plugin(share / "plugin" / omarchy.PLUGIN_ID, enable=not args.no_bar)
        print(f"menu entries in {menu}\nlauncher {desktop}\nbar widget {target}")
        return 0
    if menu.exists():
        menu.write_text(omarchy.remove_menu(menu.read_text()))
    desktop.unlink(missing_ok=True)
    icon.unlink(missing_ok=True)
    if shutil.which("omarchy-plugin-disable"):
        subprocess.run(["omarchy-plugin-disable", omarchy.PLUGIN_ID], check=False)  # noqa: S603, S607 - fixed Omarchy tool
    plugin = omarchy.config_home() / "omarchy" / "plugins" / omarchy.PLUGIN_ID
    if plugin.is_symlink():
        plugin.unlink()
    shutil.rmtree(plugin, ignore_errors=True)
    print("removed MeshCore menu entries, launcher and bar widget")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mcx", description="MeshCore for Omarchy")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status", help="daemon and radio status")
    s.add_argument("--json", action="store_true")
    sub.add_parser("widget", help="one-line JSON for the bar widget")
    sub.add_parser("open", help="open the web app")
    for name in ("contacts", "heard", "channels"):
        c = sub.add_parser(name)
        c.add_argument("--json", action="store_true")
    m = sub.add_parser("messages", help="show a conversation")
    m.add_argument("kind", choices=["dm", "channel"])
    m.add_argument("peer", help="contact name or key prefix, or channel index/name")
    m.add_argument("--json", action="store_true")
    snd = sub.add_parser("send", help="send a message (transmits)")
    snd.add_argument("kind", choices=["dm", "channel"])
    snd.add_argument("peer")
    snd.add_argument("text", nargs="+")
    snd.add_argument("--confirm-public", action="store_true", help="required to post on the Public channel")
    adv = sub.add_parser("advert", help="send an advert (transmits)")
    adv.add_argument("--flood", action="store_true")
    adv.add_argument("--yes", action="store_true")
    n = sub.add_parser("node", help="repeater/room/sensor admin (transmits)")
    n.add_argument("action", choices=["login", "logout", "status", "telemetry", "neighbours", "path"])
    n.add_argument("peer")
    t = sub.add_parser("trace", help="trace a path of repeater hashes (transmits)")
    t.add_argument("path", help="comma-separated hex hashes, e.g. a1,b2")
    b = sub.add_parser("bot", help="AI bot controls")
    b.add_argument(
        "action",
        choices=[
            "status",
            "active",
            "on",
            "off",
            "kill",
            "revive",
            "allow-contact",
            "deny-contact",
            "allow-channel",
            "deny-channel",
        ],
    )
    b.add_argument("value", nargs="?")
    mp = sub.add_parser("maps", help="offline US map")
    mp.add_argument("action", choices=["status", "download", "assets"])
    mp.add_argument("--maxzoom", type=int, default=15)
    mp.add_argument("--floor-gb", type=float, default=50.0, help="free space to always keep")
    om = sub.add_parser("omarchy", help="install or remove the menu entries, launcher and bar widget")
    om.add_argument("action", choices=["install", "remove"])
    default_share = str(Path.home() / ".local/share/mcx/share")
    om.add_argument("--share", default=default_share, help="installed share dir")
    om.add_argument("--no-bar", action="store_true", help="copy the widget but do not add it to the bar")
    flash_cli.add_parser(sub, "mcx")
    return p


COMMANDS = {
    "status": cmd_status,
    "widget": cmd_widget,
    "open": cmd_open,
    "contacts": cmd_contacts,
    "heard": cmd_heard,
    "channels": cmd_channels,
    "messages": cmd_messages,
    "send": cmd_send,
    "advert": cmd_advert,
    "node": cmd_node,
    "trace": cmd_trace,
    "bot": cmd_bot,
    "flash": flash_cli.run,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    paths = default_paths()
    try:
        if args.cmd == "maps":
            return cmd_maps(None, args, paths)
        if args.cmd == "omarchy":
            return cmd_omarchy(args)
        return COMMANDS[args.cmd](Client(paths), args)
    except (DaemonError, cfg.ConfigError, flash_cli.FlashCliError) as exc:
        print(f"mcx: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
